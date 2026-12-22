"""HTTP API endpoints: auth, research jobs, reports, image proxy and PDF."""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.agent.job_manager import get_job, start_research_job
from app.agent.research_pipeline import run_research_pipeline
from app.api.schemas import (
    LoginRequest, RegisterRequest, ReportSummary, ResearchJobResponse,
    ResearchRequest, ResearchResponse, ResearchStartResponse,
)
from app.database.database import (
    clear_reports, count_reports, delete_report, get_report, get_reports,
)
from app.services.auth import (
    SESSION_COOKIE, SESSION_DAYS, authenticate, create_session, create_user,
    current_user, delete_session, request_token,
)
from app.services.groq_service import ai_available
from app.services.pdf_service import generate_report_pdf
from app.services.web_fetcher import fetch_public_image

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["Business Research"])


def _set_session_cookie(response: Response, token: str):
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=SESSION_DAYS * 86400,
        httponly=True,
        samesite="lax",
        path="/",
    )


# ── Authentication ────────────────────────────────────────────
@router.post("/auth/register")
def register(request: RegisterRequest, response: Response):
    try:
        user = create_user(request.name, request.email, request.password)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))

    _set_session_cookie(response, create_session(user["id"]))
    return {**user, "businesses": 0}


@router.post("/auth/login")
def login(request: LoginRequest, response: Response):
    user = authenticate(request.email, request.password)
    if not user:
        raise HTTPException(status_code=401, detail="Wrong email or password")
    _set_session_cookie(response, create_session(user["id"]))
    return {**user, "businesses": count_reports(user["id"])}


@router.post("/auth/logout")
def logout(request: Request, response: Response):
    delete_session(request_token(request))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"logged_out": True}


@router.get("/auth/me")
def me(user: dict = Depends(current_user)):
    return {**user, "businesses": count_reports(user["id"])}


# ── Health ────────────────────────────────────────────────────
@router.get("/health")
def health():
    try:
        total = count_reports()
    except Exception:
        total = None
    return {
        "status": "online",
        "application": "Google Business Intelligence Agent",
        "version": "2.0.0",
        "ai_configured": ai_available(),
        "reports_saved": total,
    }


# ── Research ──────────────────────────────────────────────────
@router.post("/research", response_model=ResearchResponse)
def research_business(request: ResearchRequest, user: dict = Depends(current_user)):
    """Synchronous research endpoint (kept backward compatible)."""

    try:
        result = run_research_pipeline(request.business, user_id=user["id"])
        return {
            "report_id": result["report_id"],
            "business_name": result["business_name"],
            "report": result["report"],
            "results": result.get("results", {}),
            "intelligence": result.get("intelligence", {}),
            "status": "completed",
            "duration_seconds": result.get("duration_seconds"),
            "created_at": result.get("created_at"),
            "updated_at": result.get("updated_at"),
            "search_count": result.get("search_count"),
        }
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))
    except Exception as error:
        logger.exception("Research failed: %s", error)
        raise HTTPException(status_code=500, detail=f"Research failed: {error}")


@router.post("/research/start", response_model=ResearchStartResponse)
def start_research(request: ResearchRequest, user: dict = Depends(current_user)):
    """Start research in a background thread and return a job id for polling."""

    try:
        job_id = start_research_job(request.business, user_id=user["id"])
        return {"job_id": job_id, "status": "queued", "message": "Research job started"}
    except Exception as error:
        logger.exception("Could not start research job: %s", error)
        raise HTTPException(status_code=500, detail=f"Could not start research job: {error}")


@router.get("/research/jobs/{job_id}", response_model=ResearchJobResponse)
def research_job_status(job_id: str, user: dict = Depends(current_user)):
    job = get_job(job_id, user_id=user["id"])
    if not job:
        raise HTTPException(status_code=404, detail="Research job not found or expired")
    return job


# ── Reports ───────────────────────────────────────────────────
@router.get("/reports", response_model=list[ReportSummary])
def reports(user: dict = Depends(current_user)):
    return get_reports(limit=50, user_id=user["id"])


@router.delete("/reports")
def delete_all_reports(user: dict = Depends(current_user)):
    return {"deleted": clear_reports(user_id=user["id"])}


@router.delete("/reports/{report_id}")
def delete_saved_report(report_id: int, user: dict = Depends(current_user)):
    if not delete_report(report_id, user_id=user["id"]):
        raise HTTPException(status_code=404, detail="Report not found")
    return {"deleted": True, "report_id": report_id}


@router.get("/reports/{report_id}")
def report_details(report_id: int, user: dict = Depends(current_user)):
    report = get_report(report_id, user_id=user["id"])
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    return report


@router.get("/proxy/image")
def proxy_image(url: str, user: dict = Depends(current_user)):
    """Proxy public official-page images so the browser never hits hotlink blocks."""

    try:
        content, content_type = fetch_public_image(url)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    except Exception as error:
        logger.info("Image proxy failed for %s: %s", url, error)
        raise HTTPException(status_code=502, detail="Image could not be loaded")
    return Response(
        content=content,
        media_type=content_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.get("/reports/{report_id}/pdf")
def report_pdf(report_id: int, user: dict = Depends(current_user)):
    report = get_report(report_id, user_id=user["id"])
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    try:
        pdf_bytes = generate_report_pdf(report)
    except Exception as error:
        logger.exception("PDF generation failed for report %s: %s", report_id, error)
        raise HTTPException(status_code=500, detail=f"Could not generate PDF: {error}")
    filename = f"business-intelligence-report-{report_id}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )

import logging

from fastapi import APIRouter, HTTPException, Response

from app.agent.brain import run_agent
from app.agent.progress import get_job, start_research_job
from app.api.schemas import (
    ReportSummary, ResearchJobResponse, ResearchRequest, ResearchResponse,
    ResearchStartResponse,
)
from app.database.db import (
    clear_reports, count_reports, delete_report, get_report, get_reports,
)
from app.services.groq_service import ai_available
from app.services.pdf_service import generate_report_pdf

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["Business Research"])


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


@router.post("/research", response_model=ResearchResponse)
def research_business(request: ResearchRequest):
    """Synchronous research endpoint (kept backward compatible)."""

    try:
        result = run_agent(request.business)
        return {
            "report_id": result["report_id"],
            "business_name": result["business_name"],
            "report": result["report"],
            "results": result.get("results", {}),
            "intelligence": result.get("intelligence", {}),
            "status": "completed",
            "duration_seconds": result.get("duration_seconds"),
        }
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))
    except Exception as error:
        logger.exception("Research failed: %s", error)
        raise HTTPException(status_code=500, detail=f"Research failed: {error}")


@router.post("/research/start", response_model=ResearchStartResponse)
def start_research(request: ResearchRequest):
    """Start research in a background thread and return a job id for polling."""

    try:
        job_id = start_research_job(request.business)
        return {"job_id": job_id, "status": "queued", "message": "Research job started"}
    except Exception as error:
        logger.exception("Could not start research job: %s", error)
        raise HTTPException(status_code=500, detail=f"Could not start research job: {error}")


@router.get("/research/jobs/{job_id}", response_model=ResearchJobResponse)
def research_job_status(job_id: str):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Research job not found or expired")
    return job


@router.get("/reports", response_model=list[ReportSummary])
def reports():
    limit = 50
    return get_reports(limit=limit)


@router.delete("/reports")
def delete_all_reports():
    return {"deleted": clear_reports()}


@router.delete("/reports/{report_id}")
def delete_saved_report(report_id: int):
    if not delete_report(report_id):
        raise HTTPException(status_code=404, detail="Report not found")
    return {"deleted": True, "report_id": report_id}


@router.get("/reports/{report_id}")
def report_details(report_id: int):
    report = get_report(report_id)
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    return report


@router.get("/reports/{report_id}/pdf")
def report_pdf(report_id: int):
    report = get_report(report_id)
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

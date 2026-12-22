"""FastAPI application entry point and static page serving."""

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.database.database import create_table
from app.services.auth import get_session_user, request_token

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    create_table()
    logger.info("Business Intelligence Agent started — database ready")
    yield


app = FastAPI(
    title="Business Intelligence Research Agent",
    description=(
        "AI-powered business intelligence platform: Google Business data, official website "
        "analysis, social research, sentiment, competitors, evidence tracking and PDF reports."
    ),
    version="2.0.0",
    lifespan=lifespan,
)

app.include_router(router)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def dashboard(request: Request):
    if not get_session_user(request_token(request)):
        return FileResponse(STATIC_DIR / "login.html")
    return FileResponse(STATIC_DIR / "dashboard.html")


@app.get("/login")
def login_page():
    return FileResponse(STATIC_DIR / "login.html")

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.database.db import create_table

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent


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
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


@app.get("/")
def dashboard():
    return FileResponse(BASE_DIR / "static" / "index.html")

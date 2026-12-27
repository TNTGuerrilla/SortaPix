"""How far a scan and the download of the models are, for the Photos page."""
from fastapi import APIRouter

from analyzer.registry import analysis_unavailable_message, models
from backend import scanner
from utils import download

router = APIRouter()


@router.get("/api/progress")
def now():
    failed = models.analysis_failure()
    return {
        "failed": failed and analysis_unavailable_message(*failed),
        "loading": bool(models.analysis_loading()),
        "download": download.progress(),
        "scan": scanner.progress(),
    }

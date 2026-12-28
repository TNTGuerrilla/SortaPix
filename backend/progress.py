"""How far a scan and the download of the models are, and how much is in the
library, for every page."""
from fastapi import APIRouter

from analyzer.registry import analysis_unavailable_message, models
from backend import scanner
from database import folders
from utils import download

router = APIRouter()


@router.get("/api/progress")
def now():
    failed, scan = models.analysis_failure(), scanner.progress()
    return {
        "failed": failed and analysis_unavailable_message(*failed),
        "loading": bool(models.analysis_loading()),
        "download": download.progress(),
        "scan": scan,
        "library": None if scan else folders.library_totals(),
    }

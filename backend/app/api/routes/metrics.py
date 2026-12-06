from fastapi import APIRouter

from app.metrics import summary

router = APIRouter()


@router.get("/metrics")
def metrics() -> dict:
    """Headline numbers: verification pass rate, first-attempt approval rate, per-language breakdown."""
    return summary()
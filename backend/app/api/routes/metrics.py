import sqlite3

from fastapi import APIRouter, HTTPException

from app.metrics import summary

router = APIRouter()


@router.get("/metrics")
def metrics():
    try:
        return summary()
    except (OSError, sqlite3.Error):
        raise HTTPException(503, "Migration metrics are temporarily unavailable.") from None

"""Read a locally generated benchmark summary. The HTTP API never runs experiments."""
import json
import os
from pathlib import Path

from fastapi import APIRouter, HTTPException

router = APIRouter()
DEFAULT_SUMMARY = Path(__file__).resolve().parents[4] / "benchmarks" / "results" / "smoke" / "summary.json"


@router.get("/benchmarks/summary")
def benchmark_summary():
    path = Path(os.getenv("BENCHMARK_SUMMARY_PATH") or DEFAULT_SUMMARY)
    try:
        with path.open("rb") as stream:
            payload = stream.read(128_001)
        if len(payload) > 128_000:
            raise ValueError("Benchmark summary size limit exceeded.")
        result = json.loads(payload)
        if not isinstance(result, dict) or not isinstance(result.get("summary"), dict):
            raise ValueError("Invalid summary schema.")
        return result
    except FileNotFoundError:
        return {"status": "unavailable"}
    except (OSError, ValueError) as error:
        raise HTTPException(503, "The local benchmark summary could not be loaded.") from error

import os
from pathlib import Path
from urllib.parse import urlsplit

from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from fastapi_offline import FastAPIOffline

from app.api.input_limits import BodyLimit, validation_error

from app.api.routes import analyze, benchmarks, characterize, differential, migrate, index, jobs, metrics, repositories

app = FastAPIOffline(
    title="Legacy Migrator API",
    description="Detects legacy code patterns in JS and Python using tree-sitter.",
    version="0.1.0",
)

app.add_middleware(BodyLimit)
app.add_exception_handler(RequestValidationError, validation_error)

app.include_router(analyze.router, tags=["analysis"])
app.include_router(migrate.router, tags=["migration"])
app.include_router(characterize.router, tags=["characterization"])
app.include_router(differential.router, tags=["verification"])
app.include_router(index.router, tags=["rag"])
app.include_router(metrics.router, tags=["metrics"])
app.include_router(benchmarks.router, tags=["evaluation"])
app.include_router(repositories.router, tags=["repository migration"])
app.include_router(jobs.router, tags=["repository jobs"])


@app.get("/health")
def health():
    return {"status": "ok"}


def _loopback_origins():
    origins = []
    configured = os.getenv("LEGACY_UI_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
    for entry in configured.split(","):
        value = entry.strip()
        if not value:
            continue
        url = urlsplit(value)
        if (url.scheme not in {"http", "https"} or url.hostname not in {"localhost", "127.0.0.1", "::1"}
                or url.path or url.query or url.fragment or url.username is not None):
            raise ValueError("LEGACY_UI_CORS_ORIGINS must contain only loopback HTTP origins.")
        origins.append(value)
    return origins


app.add_middleware(
    CORSMiddleware,
    allow_origins=_loopback_origins(),
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "Idempotency-Key", "Last-Event-ID"],
)
_frontend = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if (_frontend / "index.html").is_file():
    app.mount("/ui", StaticFiles(directory=_frontend, html=True), name="frontend")
    app.add_api_route("/", lambda: RedirectResponse("/ui/"), include_in_schema=False)

from fastapi.exceptions import RequestValidationError
from fastapi_offline import FastAPIOffline

from app.api.input_limits import BodyLimit, validation_error

from app.api.routes import analyze, characterize, differential, migrate, index, jobs, metrics, repositories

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
app.include_router(repositories.router, tags=["repository migration"])
app.include_router(jobs.router, tags=["repository jobs"])


@app.get("/health")
def health():
    return {"status": "ok"}

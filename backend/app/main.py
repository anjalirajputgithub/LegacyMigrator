from fastapi import FastAPI

from app.api.routes import analyze, migrate, index, metrics

app = FastAPI(
    title="Legacy Migrator API",
    description="Detects legacy code patterns in JS and Python using tree-sitter.",
    version="0.1.0",
)

app.include_router(analyze.router, tags=["analysis"])
app.include_router(migrate.router, tags=["migration"])
app.include_router(index.router, tags=["rag"])
app.include_router(metrics.router, tags=["metrics"])


@app.get("/health")
def health():
    return {"status": "ok"}

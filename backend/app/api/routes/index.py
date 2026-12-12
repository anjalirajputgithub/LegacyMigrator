import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.models.schemas import Utf8Text
from app.rag.retrieve import index_files

router = APIRouter()
logger = logging.getLogger(__name__)


class IndexFile(BaseModel):
    path: Utf8Text = Field(min_length=1, max_length=500, description="File path used to infer the language")
    content: Utf8Text = Field(max_length=200_000)


class IndexRequest(BaseModel):
    repo_id: Utf8Text = Field(min_length=1, max_length=128, description="Repository ID to pass to /migrate")
    files: list[IndexFile] = Field(max_length=500)


class IndexResponse(BaseModel):
    repo_id: str
    files_indexed: int
    chunks_indexed: int


@router.post("/index", response_model=IndexResponse)
def index(request: IndexRequest) -> IndexResponse:
    files = {file.path: file.content for file in request.files}
    if len(files) != len(request.files):
        raise HTTPException(422, "File paths must be unique within an index request.")
    try:
        result = index_files(request.repo_id, files)
    except Exception:
        logger.warning("Repository index update could not be completed.")
        raise HTTPException(503, "Could not update the repository index. Check the index size, embedding model and Qdrant configuration.") from None
    return IndexResponse(repo_id=request.repo_id, **result)

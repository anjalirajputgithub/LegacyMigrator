from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.rag.retrieve import index_files

router = APIRouter()


class IndexFile(BaseModel):
    path: str = Field(..., description="File path, e.g. src/user.js (extension decides the language)")
    content: str


class IndexRequest(BaseModel):
    repo_id: str = Field(..., min_length=1, description="Any name you choose; pass it to /migrate later")
    files: list[IndexFile] = Field(..., min_length=1)


class IndexResponse(BaseModel):
    repo_id: str
    files_indexed: int
    chunks_indexed: int


@router.post("/index", response_model=IndexResponse)
def index(request: IndexRequest) -> IndexResponse:
    result = index_files(request.repo_id, {f.path: f.content for f in request.files})
    return IndexResponse(repo_id=request.repo_id, **result)
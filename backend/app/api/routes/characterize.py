from fastapi import APIRouter, HTTPException

from app.characterization.models import Dataset, Options, valid_source_hash
from app.characterization.service import characterize
from app.models.schemas import CharacterizeRequest

router = APIRouter()


@router.post("/characterize", response_model=Dataset)
def capture_original(request: CharacterizeRequest) -> Dataset:
    if request.source_sha256 and not valid_source_hash(request.code, request.source_sha256):
        raise HTTPException(409, "Source hash does not match the original source.")
    options = Options.model_validate(request.model_dump(include=set(Options.model_fields)))
    return characterize(request.code, request.language, options)

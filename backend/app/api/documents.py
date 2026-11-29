from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Query, Request, UploadFile
from pydantic import BaseModel

from app.documents.processing import PdfError
from app.documents.service import DocumentService, UploadError
from app.documents.store import DuplicateDocument

router = APIRouter(prefix="/documents", tags=["documents"])


class Document(BaseModel):
    id: UUID
    filename: str
    sha256: str
    size_bytes: int
    page_count: int
    chunk_count: int
    pages_without_text: list[int]
    chunk_size: int
    chunk_overlap: int
    created_at: datetime
    indexing_status: Literal["pending", "indexing", "indexed", "failed"] = "pending"
    indexing_error: str | None = None
    indexed_chunk_count: int = 0
    read_only: bool = False


class DocumentChunk(BaseModel):
    document_id: UUID
    filename: str
    page_number: int
    chunk_index: int
    char_start: int
    char_end: int
    text: str


class DocumentDetail(Document):
    chunk_offset: int
    chunks: list[DocumentChunk]


class IndexVerification(BaseModel):
    verified: bool
    status: Literal["not_indexed", "missing", "incomplete", "inconsistent", "healthy"]
    detail: str
    point_count: int | None


def documents(request: Request) -> DocumentService:
    return request.app.state.documents


def guard(request: Request, document_id: UUID, *, write: bool = False) -> None:
    demo = request.app.state.demo
    if demo:
        demo.require(request.state.demo_owner, document_id, write=write)


def visible(request: Request, row: dict) -> dict:
    demo = request.app.state.demo
    return {**row, "read_only": UUID(row["id"]) not in demo.owned(request.state.demo_owner)} if demo else row


@router.post("", status_code=201, response_model=Document)
def upload_document(request: Request, file: UploadFile):
    try:
        demo = request.app.state.demo
        if demo:
            return demo.upload(request.state.demo_owner, file.file, file.filename or "", file.size)
        return documents(request).upload(file.file, file.filename or "", file.size)
    except UploadError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    except PdfError as exc:
        raise HTTPException(422, str(exc)) from exc
    except DuplicateDocument as exc:
        raise HTTPException(409, {
            "message": "This PDF has already been uploaded.",
            "document_id": exc.document_id,
        }) from exc


@router.get("", response_model=list[Document])
def list_documents(request: Request):
    demo = request.app.state.demo
    rows = documents(request).store.list()
    if demo:
        own = demo.owned(request.state.demo_owner)
        shared = demo.owned("shared")
        return [{**row, "read_only": UUID(row["id"]) in shared}
                for row in rows if UUID(row["id"]) in own | shared]
    return rows


@router.get("/{document_id}", response_model=DocumentDetail)
def get_document(
    request: Request,
    document_id: UUID,
    chunk_offset: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
    chunk_limit: Annotated[int, Query(ge=1, le=500)] = 100,
    page_number: Annotated[int | None, Query(ge=1, le=1_000_000)] = None,
    chunk_index: Annotated[int | None, Query(ge=0, le=2**31 - 1)] = None,
):
    guard(request, document_id)
    if (page_number is None) != (chunk_index is None):
        raise HTTPException(422, "Specify both page_number and chunk_index.")
    coordinates = None if page_number is None else (page_number, chunk_index)
    document = documents(request).store.detail(document_id, chunk_offset, chunk_limit, coordinates)
    if document is None:
        raise HTTPException(404, "Document not found.")
    return visible(request, document)


@router.delete("/{document_id}", status_code=204)
def delete_document(request: Request, document_id: UUID) -> None:
    guard(request, document_id, write=True)
    request.app.state.retrieval.delete(document_id)


@router.get("/{document_id}/pages/{page_number}")
def get_page(request: Request, document_id: UUID, page_number: Annotated[int, Path(ge=1, le=1_000_000)]):
    guard(request, document_id)
    page = documents(request).store.page_excerpt(document_id, page_number, 8000)
    if page is None:
        raise HTTPException(404, "This source page is no longer available.")
    return page


@router.post("/{document_id}/index", response_model=Document)
def index_document(request: Request, document_id: UUID, force: bool = False):
    guard(request, document_id, write=True)
    return request.app.state.retrieval.index(document_id, force=force)


@router.get("/{document_id}/index/verification", response_model=IndexVerification)
def verify_index(request: Request, document_id: UUID):
    guard(request, document_id)
    return request.app.state.retrieval.verify_index(document_id)

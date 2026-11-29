import hashlib
from datetime import UTC, datetime
from typing import BinaryIO
from uuid import uuid4

from app.core.config import Settings
from app.documents.processing import extract_pdf
from app.documents.store import DocumentStore, DuplicateDocument


class UploadError(ValueError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


class DocumentService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.store = DocumentStore(settings.storage_dir, demo=settings.public_demo)

    def upload(self, stream: BinaryIO, filename: str, declared_size: int | None, *, owner: str | None = None) -> dict:
        limit = self.settings.max_upload_bytes
        too_large = f"The PDF exceeds the {limit:,}-byte upload limit."
        if declared_size is not None and declared_size > limit:
            raise UploadError(413, too_large)

        document_id = uuid4()
        staged = self.store.uploads / f"{document_id}.part"
        sha256 = hashlib.sha256()
        total = 0
        try:
            with staged.open("xb") as destination:
                while block := stream.read(1024 * 1024):
                    total += len(block)
                    if total > limit:
                        raise UploadError(413, too_large)
                    sha256.update(block)
                    destination.write(block)

            if not total:
                raise UploadError(422, "The uploaded file is empty.")
            with staged.open("rb") as source:
                if source.read(5) != b"%PDF-":
                    raise UploadError(415, "The file must contain a PDF.")

            digest = sha256.hexdigest()
            duplicate = self.store.find_duplicate(digest, owner)
            if duplicate:
                raise DuplicateDocument(duplicate)

            size, overlap = self.settings.chunk_size, self.settings.chunk_overlap
            extraction = extract_pdf(
                staged, size, overlap, layout=self.settings.experiment_index is None,
                max_pages=self.settings.max_pdf_pages,
            )
            # The incoming name is display metadata only. Handle either path separator.
            basename = filename.replace("\\", "/").rsplit("/", 1)[-1]
            safe_name = "".join(character for character in basename if character.isprintable())
            document = {
                "id": str(document_id),
                "filename": safe_name.strip()[:255] or "document.pdf",
                "sha256": digest,
                "size_bytes": total,
                "page_count": extraction.page_count,
                "chunk_count": len(extraction.chunks),
                "pages_without_text": extraction.pages_without_text,
                "chunk_size": size,
                "chunk_overlap": overlap,
                "created_at": datetime.now(UTC).isoformat(),
            }
            self.store.save(document, extraction, staged, owner=owner)
            return document
        finally:
            staged.unlink(missing_ok=True)

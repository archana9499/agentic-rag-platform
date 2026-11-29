import hashlib
import json
from pathlib import Path
from typing import Literal

import pymupdf
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,48}$")
    filename: str
    source: str = Field(min_length=1)
    license: str = Field(min_length=1)
    privacy: Literal["public", "restricted", "private"]


class Document(Entry):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    page_count: int = Field(ge=1)


class Corpus(BaseModel):
    version: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    documents: list[Document] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique(self):
        for field in ("id", "sha256", "filename"):
            values = [getattr(item, field).casefold() for item in self.documents]
            if len(values) != len(set(values)):
                raise ValueError(f"Duplicate document {field}.")
        return self

    @property
    def fingerprint(self):
        data = self.model_dump(mode="json")
        data["documents"].sort(key=lambda item: item["id"])
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def pdf_identity(root: Path, filename: str):
    if any(char in filename for char in '/\\:') or not filename.lower().endswith(".pdf"):
        raise ValueError("Use a plain PDF filename.")
    path = (root / filename).resolve(strict=True)
    if path.parent != root.resolve() or not path.is_file():
        raise ValueError("PDF path is outside the corpus directory.")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    with pymupdf.open(path) as pdf:
        if not pdf.is_pdf or pdf.needs_pass or (pdf.metadata or {}).get("encryption") or pdf.is_repaired or not pdf.page_count:
            raise ValueError(f"{filename}: invalid, encrypted or empty PDF.")
        return digest, pdf.page_count


def import_manifest(version, entries, root):
    documents = []
    for row in entries:
        entry = Entry.model_validate(row)
        digest, count = pdf_identity(root, entry.filename)
        documents.append(Document(**entry.model_dump(), sha256=digest, page_count=count))
    return Corpus(version=version, documents=documents)


def validate(corpus, root):
    for item in corpus.documents:
        if pdf_identity(root, item.filename) != (item.sha256, item.page_count):
            raise ValueError(f"{item.id}: PDF hash or page count differs from the manifest.")

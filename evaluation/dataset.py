from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Evidence(Record):
    document: str = Field(pattern=r"^[a-f0-9]{64}$")
    page: int = Field(ge=1)
    start: int = Field(ge=0)
    end: int = Field(ge=1, le=200000)
    text: str = Field(min_length=1)
    verification_status: Literal["unverified", "verified", "rejected"] = "unverified"

    @property
    def id(self):
        return f"{self.document}:{self.page}:{self.start}:{self.end}"

    @model_validator(mode="after")
    def offsets_fit(self):
        if self.end - self.start != len(self.text):
            raise ValueError("Evidence length does not match offsets.")
        return self


class Question(Record):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    question: str = Field(min_length=1, max_length=2000)
    answerable: bool
    expected_answer: str | None = Field(default=None, max_length=4000)
    evidence: list[Evidence] = Field(max_length=100)
    documents: list[str] = Field(min_length=1, max_length=100)
    category: Literal["factual", "multi_document", "multi_page", "long_document",
                      "confusing_passages", "insufficient_evidence", "agent_tools", "distractors", "ambiguous"]
    difficulty: Literal["easy", "medium", "hard"]
    review_status: Literal["draft", "human_reviewed", "fixture_verified", "rejected"]
    dataset_version: str | None = None
    review_note: str | None = None

    @model_validator(mode="after")
    def annotations_fit(self):
        if len(set(self.documents)) != len(self.documents) or any(
            len(key) != 64 or any(ch not in "0123456789abcdef" for ch in key) for key in self.documents
        ):
            raise ValueError("Use unique PDF SHA-256 hashes for documents.")
        if self.answerable:
            if not self.expected_answer or not self.evidence:
                raise ValueError("Answerable questions require an expected answer and evidence.")
        elif self.expected_answer or self.evidence:
            raise ValueError("Unanswerable questions must have no expected answer or positive evidence.")
        locations = {(item.document, item.page, item.start, item.end) for item in self.evidence}
        if len(locations) != len(self.evidence) or any(item.document not in self.documents for item in self.evidence):
            raise ValueError("Evidence must be unique and within the document scope.")
        return self


class Dataset(Record):
    version: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,64}$")
    synthetic: bool = False
    corpus_version: str | None = None
    questions: list[Question] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({item.id for item in self.questions}) != len(self.questions):
            raise ValueError("Question IDs must be unique.")
        if not self.synthetic and any(item.review_status == "fixture_verified" for item in self.questions):
            raise ValueError("Only synthetic datasets may use fixture_verified.")
        return self


def load(path: Path):
    return Dataset.model_validate_json(path.read_bytes())


def resolve(dataset: Dataset, store, *, require_indexed=True):
    documents = {item["sha256"]: item for item in store.list()}
    for question in dataset.questions:
        if question.review_status not in {"human_reviewed", "fixture_verified"}:
            raise ValueError(f"{question.id}: review required.")
        if dataset.corpus_version and not dataset.synthetic and (
            question.dataset_version != dataset.version or not question.review_note
            or any(ref.verification_status != "verified" for ref in question.evidence)
        ):
            raise ValueError(f"{question.id}: explicit evidence verification and human review are required.")
        for key in question.documents:
            document = documents.get(key)
            if document is None or (require_indexed and document["indexing_status"] != "indexed"):
                raise ValueError(f"{question.id}: document {key} is missing or not indexed.")
            if not (store.uploads / f"{UUID(document['id'])}.pdf").is_file():
                raise ValueError(f"{question.id}: original PDF is missing.")
        for evidence in question.evidence:
            document = UUID(documents[evidence.document]["id"])
            page = store.page_excerpt(document, evidence.page, evidence.end)
            if page is None or page["text"][evidence.start:evidence.end] != evidence.text:
                raise ValueError(f"{question.id}: evidence does not match the stored page.")
    return documents

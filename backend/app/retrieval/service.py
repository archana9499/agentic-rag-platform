import hashlib
import json
import logging
from contextlib import contextmanager
from threading import Lock
from time import perf_counter
from uuid import UUID, uuid5

from app.core.config import Settings
from app.core.observability import Observability, span
from app.documents.store import DocumentStore
from app.retrieval.embeddings import EmbeddingError, EmbeddingService
from app.retrieval.vectors import QdrantStore, VectorError

logger = logging.getLogger("uvicorn.error.aurora.retrieval")


def point_id(chunk: dict) -> str:
    if chunk.get("stable_chunk_id"):
        return str(UUID(chunk["stable_chunk_id"]))
    return str(uuid5(UUID(chunk["document_id"]), f"{chunk['page_number']}:{chunk['chunk_index']}"))


def source_fingerprint(chunk: dict, embedding: dict) -> str:
    fields = (
        "document_id", "filename", "page_number", "chunk_index", "char_start", "char_end",
        "text", "sha256", "chunk_size", "chunk_overlap",
    )
    data = ["token-checked-v1", embedding, [chunk[field] for field in fields]]
    if chunk.get("stable_chunk_id"):
        data.extend(chunk[field] for field in ("stable_chunk_id", "policy_version", "parent_ordinal", "branch_path"))
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


class RetrievalError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class RetrievalService:
    def __init__(self, settings: Settings, documents: DocumentStore):
        self.settings = settings
        self.documents = documents
        self.embeddings = EmbeddingService(settings)
        self.vectors = QdrantStore(settings, self.embeddings.metadata)
        self.target = hashlib.sha256(json.dumps([
            settings.qdrant_url.rstrip("/"), settings.qdrant_collection, self.embeddings.metadata
        ], sort_keys=True).encode()).hexdigest()
        self.mutations = Lock()

    @contextmanager
    def mutation(self):
        if not self.mutations.acquire(blocking=False):
            raise RetrievalError(409, "A document index update is already running. Try again shortly.")
        try:
            yield
        finally:
            self.mutations.release()

    def _document(self, document_id: UUID) -> dict:
        document = self.documents.detail(document_id, 0, 0)
        if document is None:
            raise RetrievalError(404, "Document not found.")
        if document["index_target"] not in (None, self.target):
            raise RetrievalError(409, "Restore this document's original index settings before updating it.")
        return document

    def _batches(self, document_id: UUID, document: dict):
        size = self.settings.embedding_batch_size
        for offset in range(0, document["chunk_count"], size):
            batch = self.documents.detail(document_id, offset, size)
            sources = []
            for chunk in batch["chunks"]:
                if chunk["text"].strip():
                    payload = {
                        **chunk, "sha256": document["sha256"], "chunk_size": document["chunk_size"],
                        "chunk_overlap": document["chunk_overlap"],
                    }
                    payload["source_fingerprint"] = source_fingerprint(payload, self.embeddings.metadata)
                    sources.append(payload)
            if sources:
                yield sources

    def _index_matches(self, document_id: UUID, document: dict) -> bool:
        count = 0
        for batch in self._batches(document_id, document):
            ids = [point_id(chunk) for chunk in batch]
            remote = self.vectors.payloads(ids)
            if any(remote.get(key) != chunk for key, chunk in zip(ids, batch, strict=True)):
                return False
            count += len(batch)
        return count > 0 and self.vectors.count(str(document_id)) == count

    def verify_index(self, document_id: UUID) -> dict:
        with self.mutation():
            document = self._document(document_id)
            if document["indexing_status"] != "indexed":
                return {"verified": False, "status": "not_indexed", "detail": "This document has no completed index.", "point_count": None}
            if not self.vectors.ensure(create=False):
                return {"verified": False, "status": "missing", "detail": "The index collection is missing. Use Reindex to repair.", "point_count": 0}
            count = self.vectors.count(str(document_id))
            if count < document["indexed_chunk_count"]:
                return {"verified": False, "status": "incomplete", "detail": "Fewer points exist than expected. Use Reindex to repair.", "point_count": count}
            if not self._index_matches(document_id, document):
                return {"verified": False, "status": "inconsistent", "detail": "Stored vectors differ from the source chunks. Use Reindex to repair.", "point_count": count}
            return {"verified": True, "status": "healthy", "detail": "Stored vectors match the source chunk identifiers and provenance.",
                    "point_count": count}

    def index(self, document_id: UUID, *, force: bool = False) -> dict:
        with self.mutation():
            document = self._document(document_id)
            if document["chunk_count"] == 0:
                raise RetrievalError(422, "This document has no extractable chunks to index.")

            key = str(document_id)
            already_indexed = document["indexing_status"] == "indexed"
            if already_indexed and not force and self.vectors.ensure(create=False):
                if self._index_matches(document_id, document):
                    return document

            self.documents.set_index_state(key, self.target, "indexing")
            count = 0
            try:
                if self.settings.experiment_index is None:
                    self.documents.adapt_index_chunks(key, self.embeddings.index_slices)
                    document = self._document(document_id)
                self.vectors.ensure()
                if document["index_target"] is not None:
                    self.vectors.delete(key)
                for chunks in self._batches(document_id, document):
                    embeddings = self.embeddings.encode([chunk["text"] for chunk in chunks])
                    self.vectors.upsert([
                        {
                            "id": point_id(chunk),
                            "vector": vector,
                            "payload": chunk,
                        }
                        for chunk, vector in zip(chunks, embeddings, strict=True)
                    ])
                    count += len(chunks)
                if not count:
                    raise RetrievalError(422, "This document has no nonblank chunks to index.")
                self.documents.set_index_state(key, self.target, "indexed", count=count)
            except (EmbeddingError, VectorError, RetrievalError) as exc:
                self.documents.set_index_state(key, self.target, "failed", str(exc))
                raise
            except Exception:
                self.documents.set_index_state(key, self.target, "failed", "Indexing failed. Retry indexing.")
                raise
            return self._document(document_id)

    def delete(self, document_id: UUID) -> None:
        with self.mutation():
            document = self._document(document_id)
            if document["index_target"] is not None:
                key = str(document_id)
                # Hide vectors before attempting cleanup. A timeout can mean the
                # deletion succeeded remotely, so the old index cannot be trusted.
                self.documents.set_index_state(
                    key, self.target, "failed", "Deletion was interrupted. Retry deletion or indexing."
                )
                if self.vectors.ensure(create=False):
                    self.vectors.delete(key)
            self.documents.delete(document_id)

    @contextmanager
    def search_timing(self, phase):
        started = perf_counter()
        try:
            yield
        finally:
            elapsed = perf_counter() - started
            if self.settings.public_demo and elapsed >= 2:
                logger.warning("public_search_slow phase=%s elapsed_ms=%.0f", phase, elapsed * 1000)

    def search(self, query: str, top_k: int | None, document_ids: list[UUID] | None, threshold: float | None):
        started = perf_counter()
        top_k = self.settings.search_top_k if top_k is None else top_k
        with self.search_timing("document_scope"):
            eligible = self.documents.indexed_ids(self.target)
        if document_ids is not None:
            eligible.intersection_update(str(document_id) for document_id in document_ids)
        results = []
        if eligible:
            with self.search_timing("qdrant_collection"):
                if not self.vectors.ensure(create=False):
                    raise RetrievalError(503, "The Qdrant collection is missing. Check the document indexes.")
            with self.search_timing("embedding"), span("query.embedding"):
                vector = self.embeddings.encode([query])[0]
            with self.search_timing("qdrant_query"), span("qdrant.retrieval", top_k=top_k, score_threshold=threshold,
                      collection=self.settings.qdrant_collection) as observation:
                points = self.vectors.search(vector, sorted(eligible), top_k, threshold)
                Observability.update(observation, candidate_count=len(points))
            for point in points:
                payload = point["payload"]
                if payload.get("document_id") not in eligible:
                    continue
                chunk = self.documents.indexed_chunk(
                    self.target, payload["document_id"], payload["page_number"], payload["chunk_index"]
                )
                if (
                    chunk and str(point.get("id")) == point_id(chunk)
                    and all(payload.get(key) == value for key, value in chunk.items())
                    and payload.get("source_fingerprint") == source_fingerprint(chunk, self.embeddings.metadata)
                ):
                    results.append({**chunk, "score": point["score"]})
        return {
            "results": results,
            "configuration": {
                "collection": self.settings.qdrant_collection, "distance": "cosine",
                "embedding": self.embeddings.metadata, "top_k": top_k,
                "document_ids": document_ids, "score_threshold": threshold,
            },
            "retrieval_ms": (perf_counter() - started) * 1000,
        }

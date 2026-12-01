import json
import os
from uuid import uuid4

import httpx
import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.retrieval.embeddings import EmbeddingError, EmbeddingService


class FakeModel:
    max_seq_length = 256

    def __init__(self):
        self.calls = []

    def get_sentence_embedding_dimension(self):
        return 384

    def tokenizer(self, texts, **kwargs):
        assert kwargs["truncation"] is False
        return {"input_ids": [[0] * (len(text.split()) + 2) for text in texts]}

    def encode(self, texts, **kwargs):
        self.calls.append((texts, kwargs))
        vectors = []
        for text in texts:
            vectors.append(([1.0, 0.0] if "cat" in text.lower() else [0.0, 1.0]) + [0.0] * 382)
        return FakeArray(vectors)


class FakeArray(list):
    def tolist(self):
        return list(self)


class FakeQdrant:
    def __init__(self):
        self.config = None
        self.points = {}
        self.writes = 0
        self.fail_write = None
        self.offline = False

    def __call__(self, request):
        if self.offline:
            raise httpx.ConnectError("offline", request=request)
        path = request.url.path
        method = request.method
        data = json.loads(request.content) if request.content else {}
        if path.endswith("/knowledge_chunks"):
            if method == "PUT":
                self.config = {"params": {"vectors": data["vectors"]}, "metadata": data["metadata"]}
                return self.response(True)
            if self.config is None:
                return httpx.Response(404)
            return self.response({"config": self.config})

        if path.endswith("/points") and method == "PUT":
            self.writes += 1
            if self.writes == self.fail_write:
                return httpx.Response(500)
            self.points.update((point["id"], point) for point in data["points"])
            return self.response({"status": "completed"})

        if path.endswith("/points") and method == "POST":
            return self.response([self.points[key] for key in data["ids"] if key in self.points])

        ids = data["filter"]["must"][0]["match"]["any"]
        points = [point for point in self.points.values() if point["payload"]["document_id"] in ids]
        if path.endswith("/count"):
            return self.response({"count": len(points)})
        if path.endswith("/delete"):
            for point in points:
                del self.points[point["id"]]
            return self.response({"status": "completed"})
        if path.endswith("/query"):
            results = [
                {**point, "score": sum(a * b for a, b in zip(point["vector"], data["query"]))}
                for point in points
            ]
            ranked = sorted(results, key=lambda result: -result["score"])
            ranked = [result for result in ranked if result["score"] >= data.get("score_threshold", -1)]
            return self.response({"points": ranked[:data["limit"]]})
        raise AssertionError(f"Unexpected Qdrant request: {method} {path}")

    @staticmethod
    def response(result):
        return httpx.Response(200, json={"result": result})


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, storage_dir=tmp_path, embedding_batch_size=1)


@pytest.fixture
def stack(settings, monkeypatch):
    app = create_app(settings)
    retrieval = app.state.retrieval
    vectors = FakeQdrant()
    retrieval.vectors.client.close()
    retrieval.vectors.client = httpx.Client(
        base_url=settings.qdrant_url, transport=httpx.MockTransport(vectors),
    )
    model = FakeModel()
    monkeypatch.setattr(retrieval.embeddings, "_load", lambda: model)
    with TestClient(app) as client:
        yield client, vectors, model, retrieval


def upload(client, name, *pages):
    with pymupdf.open() as pdf:
        for text in pages:
            page = pdf.new_page()
            if text:
                page.insert_text((72, 72), text)
        content = pdf.tobytes()
    response = client.post("/documents", files={"file": (f"{name}.pdf", content, "application/pdf")})
    assert response.status_code == 201, response.text
    assert response.json()["indexing_status"] == "pending"
    return response.json()["id"]


def index(client, document_id):
    return client.post(f"/documents/{document_id}/index")


def search(client, **body):
    return client.post("/api/search", json={"query": "cats", "score_threshold": -1, **body})


def test_application_relevance_and_read_only_verification(stack):
    client, vectors, model, _ = stack
    key = upload(client, "cats", "A cats passage.")
    other = upload(client, "birds", "Birds fly over hills.")
    assert index(client, key).status_code == index(client, other).status_code == 200
    default_search = client.post("/api/search", json={"query": "cats"})
    assert [item["document_id"] for item in default_search.json()["results"]] == [key]
    assert len(search(client, score_threshold=0).json()["results"]) == 2
    route = f"/documents/{key}/index/verification"
    writes, encodes = vectors.writes, len(model.calls)
    checked = client.get(route).json()
    assert checked["verified"] and checked["point_count"] == 1
    point = next(p for p in vectors.points.values() if p["payload"]["document_id"] == key)
    point["payload"]["text"] = "Corrupted"
    assert client.get(route).json()["verified"] is False
    assert vectors.writes == writes and len(model.calls) == encodes
    assert client.post(f"/documents/{key}/index?force=true").status_code == 200
    assert client.get(route).json()["verified"]
    assert len(vectors.points) == 2


def test_chunk_navigation_finds_the_exact_paginated_row(stack):
    client, _, _, _ = stack
    key = upload(client, "multi", *[f"Physical page {number}." for number in range(1, 16)])
    route = f"/documents/{key}"
    data = client.get(route, params={"page_number": 12, "chunk_index": 0, "chunk_limit": 5}).json()
    assert data["chunk_offset"] == 10
    assert data["chunks"][1]["text"] == "Physical page 12."
    assert client.get(route, params={"page_number": 12, "chunk_index": 9}).status_code == 404
    assert client.get(route + "/pages/12").json()["text"] == "Physical page 12."


def test_dense_pdf_indexing_preserves_offsets_and_reuses_points(stack):
    client, vectors, model, retrieval = stack
    with pymupdf.open() as pdf:
        dense = pdf.new_page()
        for line in range(20):
            dense.insert_text((55, 45 + line * 18), "! " * 35)
        pdf.new_page().insert_text((55, 45), "An ordinary second page.")
        data = pdf.tobytes()

    response = client.post("/documents", files={"file": ("dense.pdf", data, "application/pdf")})
    assert response.status_code == 201, response.text
    document = response.json()
    key = document["id"]
    route = f"/documents/{key}"
    old = client.get(route).json()["chunks"]
    expected_page = retrieval.documents.page_excerpt(key, 1, 10000)["text"]
    assert any(len(chunk["text"].split()) + 2 > 256 for chunk in old)

    result = index(client, key)
    assert result.status_code == 200, result.text
    current = client.get(route).json()["chunks"]
    assert result.json()["indexed_chunk_count"] == len(current) > len(old)
    assert [chunk for chunk in current if chunk["page_number"] == 2] == [
        chunk for chunk in old if chunk["page_number"] == 2
    ]
    assert retrieval.documents.page_excerpt(key, 1, 10000)["text"] == expected_page
    assert all(
        chunk["text"] == expected_page[chunk["char_start"]:chunk["char_end"]]
        for chunk in current if chunk["page_number"] == 1
    )
    assert all(len(text.split()) + 2 <= 256 for texts, _ in model.calls for text in texts)
    hits = search(client, document_ids=[key], top_k=100).json()["results"]
    assert len(hits) == len(current)
    for hit in hits:
        source = retrieval.documents.source_chunk(key, hit["page_number"], hit["chunk_index"], 10000)
        assert source["text"] == hit["text"]
        assert (source["char_start"], source["char_end"]) == (hit["char_start"], hit["char_end"])
    writes = vectors.writes
    assert index(client, key).status_code == 200
    assert vectors.writes == writes
    assert client.delete(route).status_code == 204
    assert not vectors.points


def test_index_slices_counts_special_tokens_and_preserves_whitespace(settings, monkeypatch):
    service = EmbeddingService(settings)
    monkeypatch.setattr(service, "_load", FakeModel)
    exact = "x " * 254
    too_long = "x " * 255
    assert service.index_slices([exact, "   "]) == [[(0, len(exact))], [(0, 3)]]
    midpoint = len(too_long) // 2
    assert service.index_slices([too_long]) == [[(0, midpoint), (midpoint, len(too_long))]]


def test_embedding_batch_dimensions_and_model_reuse(settings, monkeypatch):
    settings.embedding_batch_size = 2
    service = EmbeddingService(settings)
    model = FakeModel()
    loads = []

    def load():
        loads.append(True)
        return model

    monkeypatch.setattr(service, "_load", load)
    assert service.encode([]) == []
    assert not loads
    vectors = service.encode(["cats", "dogs"])
    assert len(vectors) == 2 and all(len(row) == 384 for row in vectors)
    assert service.encode(["cats"])[0] == vectors[0]
    assert loads == [True]
    assert model.calls[0][1]["batch_size"] == 2
    assert model.calls[0][1]["normalize_embeddings"] is True
    with pytest.raises(EmbeddingError, match="blank"):
        service.encode(["  "])


def test_embedding_rejects_dimension_mismatch(settings, monkeypatch):
    settings.embedding_dimensions = 3
    service = EmbeddingService(settings)
    monkeypatch.setattr(service, "_load", FakeModel)
    with pytest.raises(EmbeddingError, match="dimensions"):
        service.encode(["cats"])


def test_embedding_rejects_long_input_before_inference(settings, monkeypatch):
    from app.retrieval.embeddings import EmbeddingInputTooLong

    service = EmbeddingService(settings)
    model = FakeModel()
    monkeypatch.setattr(service, "_load", lambda: model)
    assert len(service.encode(["x " * 254])[0]) == 384
    with pytest.raises(EmbeddingInputTooLong, match="256 tokens"):
        service.encode(["x " * 255])
    assert len(model.calls) == 1


def exercise_search(client):
    cats = upload(client, "cats", None, "Cats are mammals")
    dogs = upload(client, "dogs", "Dogs are mammals")
    assert search(client).json()["results"] == []
    for document in (cats, dogs):
        response = index(client, document)
        assert response.status_code == 200, response.text
        assert response.json()["indexing_status"] == "indexed"
    result = search(client, top_k=1).json()
    hit, = result["results"]
    assert hit["document_id"] == cats
    assert hit["filename"] == "cats.pdf" and hit["page_number"] == 2 and hit["chunk_index"] == 0
    assert hit["text"] == "Cats are mammals" and hit["char_end"] == 16
    assert result["configuration"]["embedding"]["dimensions"] == 384
    assert result["configuration"]["top_k"] == 1
    assert result["retrieval_ms"] >= 0
    assert search(client, document_ids=[dogs], score_threshold=0.5).json()["results"] == []
    assert search(client, document_ids=[dogs]).json()["results"][0]["document_id"] == dogs
    return cats


def test_index_search_reindex_and_cleanup(stack):
    client, vectors, model, _ = stack
    cats = exercise_search(client)
    original = set(vectors.points)
    calls = len(model.calls)
    assert index(client, cats).status_code == 200
    assert len(model.calls) == calls and len(vectors.points) == 2
    cat_point = next(key for key, point in vectors.points.items() if point["payload"]["document_id"] == cats)
    del vectors.points[cat_point]
    assert index(client, cats).status_code == 200
    assert set(vectors.points) == original
    assert client.delete(f"/documents/{cats}").status_code == 204
    assert client.get(f"/documents/{cats}").status_code == 404
    assert cat_point not in vectors.points
    assert search(client, document_ids=[cats]).json()["results"] == []


def test_partial_failure_and_retry(stack):
    client, vectors, _, _ = stack
    document = upload(client, "multiple", "Cats", "dogs")
    vectors.fail_write = 2
    assert index(client, document).status_code == 503
    assert len(vectors.points) == 1
    entry = client.get(f"/documents/{document}").json()
    assert entry["indexing_status"] == "failed" and entry["chunk_count"] == 2
    assert search(client).json()["results"] == []
    assert index(client, document).status_code == 200
    assert len(vectors.points) == 2


def test_same_count_changed_sources_reindex_and_stale_hits_are_hidden(stack):
    client, vectors, model, retrieval = stack
    document = upload(client, "cats", "Cats are mammals")
    assert index(client, document).status_code == 200
    old_point, = vectors.points
    old_fingerprint = vectors.points[old_point]["payload"]["source_fingerprint"]
    with retrieval.documents.connect() as connection:
        connection.execute("UPDATE chunks SET text = ? WHERE document_id = ?", ("Dogs are mammals", document))
        connection.execute("UPDATE documents SET chunk_overlap = 100 WHERE id = ?", (document,))
    assert len(vectors.points) == 1
    assert search(client).json()["results"] == []
    calls = len(model.calls)
    assert index(client, document).status_code == 200
    assert len(model.calls) == calls + 1
    assert set(vectors.points) == {old_point}
    assert vectors.points[old_point]["payload"]["source_fingerprint"] != old_fingerprint
    assert search(client).json()["results"][0]["text"] == "Dogs are mammals"


def test_legacy_payload_is_hidden_and_rebuilt(stack):
    client, vectors, _, _ = stack
    document = upload(client, "cats", "Cats are mammals")
    assert index(client, document).status_code == 200
    point, = vectors.points.values()
    point["payload"].pop("source_fingerprint")
    assert search(client).json()["results"] == []
    assert index(client, document).status_code == 200
    assert search(client).json()["results"][0]["document_id"] == document


def test_chat_uses_existing_retrieval_filters_and_provenance(stack, monkeypatch):
    from app.chat.llm import Generation

    client, _, _, _ = stack
    document = upload(client, "cats", None, "Cats are mammals.")
    other = upload(client, "more-cats", "Cats have whiskers")
    for key in (document, other):
        assert index(client, key).status_code == 200

    def generate(prompt_input):
        assert json.loads(prompt_input)["evidence"] == [{"id": 1, "text": "Cats are mammals."}]
        return Generation(
            '{"status":"answered","claims":[{"text":"Cats are mammals.","evidence_ids":[1],"supporting_quotes":["Cats are mammals."]}]}', "test-model",
        )

    monkeypatch.setattr(client.app.state.chat.llm, "generate", generate)
    response = client.post("/api/v1/chat", json={
        "question": "cats", "document_ids": [document], "top_k": 2, "score_threshold": 0.3,
    })
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["configuration"]["document_ids"] == [document]
    assert data["configuration"]["score_threshold"] == 0.3
    assert data["citations"][0]["page_number"] == 2


def test_qdrant_outage_preserves_document(stack):
    client, vectors, _, _ = stack
    document = upload(client, "cats", "Cats")
    vectors.offline = True
    assert index(client, document).status_code == 503
    assert client.get(f"/documents/{document}").json()["indexing_status"] == "failed"
    vectors.offline = False
    assert index(client, document).status_code == 200
    vectors.offline = True
    assert search(client).status_code == 503
    assert client.delete(f"/documents/{document}").status_code == 503
    assert client.get(f"/documents/{document}").json()["chunks"][0]["text"] == "Cats"
    vectors.offline = False
    assert client.delete(f"/documents/{document}").status_code == 204
    assert not vectors.points


def test_validation_and_incompatible_collection(stack):
    client, vectors, _, _ = stack
    textless = upload(client, "empty", None)
    assert index(client, textless).status_code == 422
    assert index(client, uuid4()).status_code == 404
    for body in ({"query": "  "}, {"top_k": 0}, {"document_ids": ["invalid"]}, {"score_threshold": 2}):
        assert search(client, **body).status_code == 422
    document = upload(client, "cats", "cats")
    vectors.config = {"params": {"vectors": {"size": 384, "distance": "Cosine"}}, "metadata": {}}
    assert index(client, document).status_code == 409
    assert not vectors.points


def test_legacy_documents_and_interrupted_state(settings, monkeypatch):
    app = create_app(settings)
    store = app.state.documents.store
    with TestClient(app) as client:
        legacy_id = upload(client, "legacy", "Legacy cat notes")
        interrupted_id = upload(client, "interrupted", "Interrupted cat notes")
        with store.connect() as connection:
            connection.execute("DROP TABLE document_index")

    migrated = create_app(settings)
    retrieval = migrated.state.retrieval
    vectors = FakeQdrant()
    retrieval.vectors.client.close()
    retrieval.vectors.client = httpx.Client(
        base_url=settings.qdrant_url, transport=httpx.MockTransport(vectors),
    )
    monkeypatch.setattr(retrieval.embeddings, "_load", FakeModel)
    with TestClient(migrated) as client:
        assert client.get(f"/documents/{legacy_id}").json()["indexing_status"] == "pending"
        assert index(client, legacy_id).status_code == 200
        store.set_index_state(interrupted_id, retrieval.target, "indexing")

    with TestClient(create_app(settings)) as restarted:
        document = restarted.get(f"/documents/{interrupted_id}").json()
        assert document["indexing_status"] == "failed"
        assert "interrupted" in document["indexing_error"]
        assert document["chunks"][0]["text"] == "Interrupted cat notes"


@pytest.mark.skipif(not os.getenv("QDRANT_TEST_URL"), reason="Set QDRANT_TEST_URL for live Qdrant")
def test_live_qdrant(settings, monkeypatch):
    settings.qdrant_url = os.environ["QDRANT_TEST_URL"]
    settings.qdrant_collection = f"test_{uuid4().hex}"
    app = create_app(settings)
    retrieval = app.state.retrieval
    monkeypatch.setattr(retrieval.embeddings, "_load", FakeModel)
    with TestClient(app) as client:
        try:
            cats = exercise_search(client)
            assert index(client, cats).status_code == 200
            assert retrieval.vectors.count(cats) == 1
            assert client.delete(f"/documents/{cats}").status_code == 204
            assert retrieval.vectors.count(cats) == 0
        finally:
            cleanup = retrieval.vectors.client.delete(retrieval.vectors.path)
            if cleanup.status_code != 404:
                cleanup.raise_for_status()

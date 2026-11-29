import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from uuid import uuid4

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.documents.service import DocumentService, UploadError
from app.main import create_app


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None,
        storage_dir=tmp_path,
        chunk_size=10,
        chunk_overlap=2,
        max_upload_bytes=8192,
        cors_origins=["http://localhost:5173"],
    )


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.fixture
def pdf_bytes():
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), "Page one text")
        pdf.new_page()
        pdf.new_page().insert_text((72, 72), "Page three text")
        return pdf.tobytes()


def upload(client, content, filename="example.pdf"):
    return client.post("/documents", files={"file": (filename, content, "application/pdf")})


def test_document_lifecycle(client, settings, pdf_bytes):
    assert client.get("/documents").json() == []
    created = upload(client, pdf_bytes, "../../example.pdf")
    assert created.status_code == 201
    document = created.json()
    document_id = document["id"]
    assert document["filename"] == "example.pdf"
    assert document["sha256"] == hashlib.sha256(pdf_bytes).hexdigest()
    assert document["size_bytes"] == len(pdf_bytes)
    assert document["page_count"] == 3
    assert document["chunk_count"] == 4
    assert document["pages_without_text"] == [2]
    assert (document["chunk_size"], document["chunk_overlap"]) == (10, 2)
    saved = settings.storage_dir / "uploads" / f"{document_id}.pdf"
    assert saved.read_bytes() == pdf_bytes
    assert client.get("/documents").json() == [document]

    path = f"/documents/{document_id}"
    result = client.get(path)
    assert result.status_code == 200
    chunks = result.json()["chunks"]
    assert [(chunk["page_number"], chunk["chunk_index"]) for chunk in chunks] == [
        (1, 0), (1, 1), (3, 0), (3, 1),
    ]
    assert chunks[0] == {
        "document_id": document_id,
        "filename": "example.pdf",
        "page_number": 1,
        "chunk_index": 0,
        "char_start": 0,
        "char_end": 10,
        "text": "Page one t",
    }
    assert client.get(path, params={"chunk_offset": 2, "chunk_limit": 1}).json()["chunks"] == chunks[2:3]
    assert client.get(path, params={"chunk_limit": 0}).status_code == 422

    deleted = client.delete(path)
    assert deleted.status_code == 204
    assert not deleted.content
    assert not saved.exists()
    assert client.delete(path).status_code == 404
    assert client.get(path).status_code == 404
    assert client.get("/documents").json() == []
    with sqlite3.connect(settings.storage_dir / "documents.sqlite3") as database:
        assert database.execute("SELECT COUNT(*) FROM chunks").fetchone() == (0,)
    assert upload(client, pdf_bytes).status_code == 201


def test_duplicate_concurrent_upload_and_restart(client, settings, pdf_bytes):
    with ThreadPoolExecutor(max_workers=2) as executor:
        requests = [executor.submit(upload, client, pdf_bytes, f"{name}.pdf") for name in ("a", "b")]
        results = {result.status_code: result.json() for result in (job.result() for job in requests)}

    assert set(results) == {201, 409}
    document = results[201]
    assert results[409]["detail"]["document_id"] == document["id"]
    assert len(list((settings.storage_dir / "uploads").iterdir())) == 1
    with TestClient(create_app(settings)) as restarted:
        assert restarted.get("/documents").json() == [document]
        assert upload(restarted, pdf_bytes).status_code == 409


@pytest.mark.parametrize(
    ("content", "status", "detail"),
    [
        (b"", 422, "empty"),
        (b"plain text", 415, "contain a PDF"),
        (b"%PDF-1.7\ninvalid data", 422, "malformed"),
        (b"x" * 8193, 413, "upload limit"),
    ],
)
def test_invalid_uploads_leave_no_artifacts(client, settings, content, status, detail):
    response = upload(client, content)
    assert response.status_code == status
    assert detail in response.json()["detail"]
    assert client.get("/documents").json() == []
    assert not list((settings.storage_dir / "uploads").iterdir())


def test_actual_size_is_checked_without_declared_size(settings):
    service = DocumentService(settings)
    service.store.initialize()
    with pytest.raises(UploadError, match="upload limit"):
        service.upload(BytesIO(b"x" * (settings.max_upload_bytes + 1)), "big.pdf", None)
    assert not list(service.store.uploads.iterdir())


def test_multipart_body_limit_keeps_cors_headers(client):
    response = client.post(
        "/documents",
        files={"file": ("large.pdf", b"x" * (100 * 1024), "application/pdf")},
        headers={"Origin": "http://localhost:5173"},
    )
    assert response.status_code == 413
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_encrypted_pdf(client):
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), "Protected")
        encrypted = pdf.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="reader"
        )
    response = upload(client, encrypted)
    assert response.status_code == 422
    assert "Encrypted" in response.json()["detail"]


def test_image_only_pdf_is_stored_with_warning(client):
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        pixel = pymupdf.Pixmap(pymupdf.csRGB, 1, 1, b"\xff\x00\x00", False)
        page.insert_image(pymupdf.Rect(0, 0, 100, 100), pixmap=pixel)
        image_only = pdf.tobytes()
    response = upload(client, image_only)
    assert response.status_code == 201
    assert response.json()["pages_without_text"] == [1]
    assert response.json()["chunk_count"] == 0


def test_document_cors_preflight_and_unknown_id(client):
    response = client.options(
        f"/documents/{uuid4()}",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "DELETE"},
    )
    assert response.status_code == 200
    assert "POST" in response.headers["access-control-allow-methods"]
    assert "DELETE" in response.headers["access-control-allow-methods"]
    assert client.get(f"/documents/{uuid4()}").status_code == 404
    assert client.get("/documents/not-a-uuid").status_code == 422
    assert client.post("/documents").status_code == 422

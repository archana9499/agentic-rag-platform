import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def test_health_contract():
    client = TestClient(create_app(Settings(_env_file=None, cors_origins=[])))

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize(
    ("origin", "expected_status", "expected_origin"),
    [
        ("http://localhost:5174", 200, "http://localhost:5174"),
        ("http://localhost:5173", 400, None),
    ],
)
def test_cors_reads_environment(monkeypatch, origin, expected_status, expected_origin):
    monkeypatch.setenv("APP_CORS_ORIGINS", '["http://localhost:5174"]')
    client = TestClient(create_app())

    response = client.options(
        "/health",
        headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
    )

    assert response.status_code == expected_status
    assert response.headers.get("access-control-allow-origin") == expected_origin

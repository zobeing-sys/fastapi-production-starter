import pytest
from fastapi.testclient import TestClient

from app import __version__
from app.main import create_app
from tests.helpers import make_settings


def test_root_is_not_exposed(client: TestClient) -> None:
    # The public metadata root was removed; nothing is served at "/".
    response = client.get("/")
    assert response.status_code == 404
    assert __version__ not in response.text


def test_health_returns_ok(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_does_not_query_the_database() -> None:
    settings = make_settings(
        database_url="postgresql://invalid:invalid@127.0.0.1:1/does-not-exist"
    )
    with TestClient(create_app(settings)) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_interactive_docs_and_schema_are_disabled(client: TestClient, path) -> None:
    assert client.get(path).status_code == 404


def test_empty_cors_does_not_allow_all_origins(client: TestClient) -> None:
    response = client.get("/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in {
        key.lower() for key in response.headers
    }


def test_configured_cors_origin_is_echoed() -> None:
    settings = make_settings(cors_origins="http://localhost:3000")
    with TestClient(create_app(settings)) as client:
        response = client.get(
            "/health",
            headers={"Origin": "http://localhost:3000"},
        )
    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == "http://localhost:3000"

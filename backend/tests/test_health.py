from fastapi.testclient import TestClient

from app import __version__
from app.main import create_app


def test_health() -> None:
    with TestClient(create_app(database_url="sqlite://")) as client:
        response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["version"] == __version__

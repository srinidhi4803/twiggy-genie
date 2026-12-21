from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from backend.main import create_app


def test_health():
    with TestClient(create_app()) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}


def test_readiness_database_failure(monkeypatch):
    def unavailable():
        raise OperationalError(None, None, Exception("Connection failed"))

    monkeypatch.setattr("backend.main.get_engine", unavailable)

    with TestClient(create_app()) as client:
        response = client.get("/ready")
        assert response.status_code == 503
        assert response.json() == {"detail": "Database unavailable"}

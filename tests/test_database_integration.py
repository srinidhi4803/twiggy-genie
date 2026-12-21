from fastapi.testclient import TestClient

from backend.main import create_app


def test_readiness_with_real_postgres():
    with TestClient(create_app()) as client:
        response = client.get("/ready")
        assert response.status_code == 200
        assert response.json() == {"status": "ready"}

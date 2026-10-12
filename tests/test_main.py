from fastapi.testclient import TestClient

from app.main import app


@app.get("/api/_boom")
def _boom():
    raise RuntimeError("secret internal detail")


client = TestClient(app, raise_server_exceptions=False)


def test_health_has_security_headers():
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_error_hides_internal_detail():
    r = client.get("/api/_boom")
    assert r.status_code == 500
    assert "secret" not in r.text


def test_docs_disabled_by_default():
    assert client.get("/openapi.json").status_code == 404

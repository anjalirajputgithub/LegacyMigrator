from fastapi.testclient import TestClient

from app.main import app


def test_http_validation_does_not_echo_the_source_payload():
    response = TestClient(app).post("/migrate", json={"language": "credentials-example", "code": "test secret"})
    assert response.status_code == 422
    assert "credentials-example" not in response.text
    assert "test secret" not in response.text


def test_http_rejects_an_oversized_body_without_validating_json():
    response = TestClient(app).post("/index", content=b" " * (2 * 1024 * 1024 + 1))
    assert response.status_code == 413


def test_invalid_unicode_is_a_safe_validation_error():
    response = TestClient(app).post(
        "/migrate", content=b'{"code":"\\ud800","language":"python"}',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422


def test_chunked_requests_are_also_subject_to_the_body_limit():
    response = TestClient(app).post("/index", content=(b"x" * (1024 * 1024) for _ in range(3)))
    assert response.status_code == 413


def test_swagger_assets_are_served_by_the_local_app():
    import re

    client = TestClient(app)
    docs = client.get("/docs")
    assert docs.status_code == 200
    asset_paths = re.findall(r'(?:href|src)="([^"]*swagger[^"]*\.(?:js|css))"', docs.text)
    assert len(asset_paths) == 2
    for path in asset_paths:
        assert path.startswith("/")
        assert client.get(path).status_code == 200

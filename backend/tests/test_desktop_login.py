"""Installed WebView login: local cookie never grants online or cross-site access."""

import os

from fastapi.testclient import TestClient

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "gestionale_test")

from backend import server


LOCAL_HEADERS = {"Host": "127.0.0.1:18085", "Origin": "http://127.0.0.1:18085"}


def _standalone(monkeypatch):
    monkeypatch.setenv("GESTIONALE_DESKTOP_STRICT_MODE", "1")
    monkeypatch.setenv("GESTIONALE_DESKTOP_STANDALONE_MODE", "1")
    monkeypatch.setenv("APP_USERNAME", "desktop")
    monkeypatch.setenv("APP_PASSWORD", "local-test-password")


def test_webview_login_opens_local_app_and_rejects_cross_site_writes(monkeypatch):
    _standalone(monkeypatch)
    client = TestClient(server.app)
    page = client.get("/desktop-login", headers={"Host": "127.0.0.1:18085"})
    assert page.status_code == 200
    assert "Accesso al gestionale locale" in page.text
    assert page.headers["cache-control"] == "no-store"

    blocked = client.post("/desktop-login", headers=LOCAL_HEADERS,
                          data={"username": "desktop", "password": "wrong"})
    assert blocked.status_code == 401
    assert "set-cookie" not in blocked.headers

    signed_in = client.post("/desktop-login", headers=LOCAL_HEADERS,
                            data={"username": "desktop", "password": "local-test-password"},
                            follow_redirects=False)
    assert signed_in.status_code == 303
    assert signed_in.headers["location"] == "/"
    assert "httponly" in signed_in.headers["set-cookie"].lower()
    assert "samesite=strict" in signed_in.headers["set-cookie"].lower()

    # CI intentionally runs without a compiled React frontend. A protected
    # endpoint returning its own 404 proves the session passed authentication.
    protected = client.get("/api/endpoint-inesistente", headers={"Host": "127.0.0.1:18085"})
    assert protected.status_code == 404

    cross_site = client.post("/api/endpoint-inesistente", headers={
        "Host": "127.0.0.1:18085", "Origin": "https://evil.example"})
    assert cross_site.status_code == 403
    same_origin = client.post("/api/endpoint-inesistente", headers=LOCAL_HEADERS)
    assert same_origin.status_code in {404, 405}


def test_login_is_unavailable_outside_standalone(monkeypatch):
    monkeypatch.delenv("GESTIONALE_DESKTOP_STANDALONE_MODE", raising=False)
    monkeypatch.delenv("GESTIONALE_DESKTOP_STRICT_MODE", raising=False)
    monkeypatch.setenv("APP_USERNAME", "online")
    monkeypatch.setenv("APP_PASSWORD", "online-password")
    client = TestClient(server.app)
    response = client.get("/desktop-login")
    assert response.status_code == 401
    assert "set-cookie" not in response.headers

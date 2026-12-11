"""Operator sign-in that checks and reveals SONIC_API_KEY on the Space."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sonicagent_rt.api.routes import admin

PASSWORD = "operator-password-1234567"
KEY = "k" * 32


def _load_app():
    path = Path(__file__).resolve().parents[1] / "app.py"
    spec = importlib.util.spec_from_file_location("sonicagent_hf_app_admin", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.app


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("SONIC_ADMIN_PASSWORD", PASSWORD)
    admin.limiter.reset()
    admin.sessions.clear()
    app = _load_app()
    with TestClient(app, base_url="https://testserver") as c:
        c.app.state.settings.api_key = KEY
        yield c
    admin.limiter.reset()
    admin.sessions.clear()


def test_admin_is_invisible_without_a_strong_password(monkeypatch):
    for value in ("", "short"):
        monkeypatch.setenv("SONIC_ADMIN_PASSWORD", value)
        with TestClient(_load_app()) as c:
            assert c.get("/admin/status").status_code == 404
            assert c.post("/admin/login", json={"password": value}).status_code == 404
            assert c.post("/admin/api-key/reveal").status_code == 404


def test_reveal_requires_sign_in(client):
    st = client.get("/admin/status")
    assert st.status_code == 200 and st.json() == {"enabled": True, "signed_in": False}
    assert st.headers["cache-control"] == "no-store"
    assert client.post("/admin/api-key/reveal").status_code == 401


def test_sign_in_reveal_and_sign_out(client):
    r = client.post("/admin/login", json={"password": PASSWORD})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    for flag in ("httponly", "secure", "samesite=strict", "path=/admin"):
        assert flag in cookie
    assert PASSWORD not in r.text
    st = client.get("/admin/status").json()
    assert st["signed_in"] and st["api_key"]["usable"] and KEY not in str(st)
    rev = client.post("/admin/api-key/reveal")
    assert rev.status_code == 200 and rev.json()["api_key"] == KEY
    assert rev.headers["cache-control"] == "no-store"
    client.post("/admin/logout")
    assert client.post("/admin/api-key/reveal").status_code == 401


def test_wrong_password_is_rate_limited(client):
    for _ in range(5):
        assert client.post("/admin/login", json={"password": "nope"}).status_code == 401
    r = client.post("/admin/login", json={"password": PASSWORD})
    assert r.status_code == 429 and "Retry-After" in r.headers


def test_cross_site_and_cross_origin_are_refused(client):
    client.post("/admin/login", json={"password": PASSWORD})
    assert client.post("/admin/api-key/reveal", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert client.post("/admin/api-key/reveal", headers={"origin": "https://evil.example"}).status_code == 403
    ok = client.post("/admin/api-key/reveal", headers={"origin": "https://testserver"})
    assert ok.status_code == 200


def test_key_status_explains_an_unusable_key():
    st = admin.key_status("short-key-12345678", strong_required=True)
    assert not st["usable"] and st["minimum_length"] == 24
    assert "shorter" in st["problems"][0]
    assert admin.key_status("", strong_required=False)["problems"] == ["SONIC_API_KEY is not set"]
    assert admin.key_status("x" * 30, strong_required=True)["usable"]


def test_ui_has_admin_dialog_without_inline_secrets():
    ui = Path(__file__).resolve().parents[1] / "ui"
    html = (ui / "index.html").read_text(encoding="utf-8")
    js = (ui / "admin.js").read_text(encoding="utf-8")
    assert 'id="adminDialog"' in html and 'src="/ui-assets/admin.js' in html
    assert "innerHTML" not in js and "localStorage" not in js and "sessionStorage" not in js


def test_admin_button_is_always_visible_and_explains_how_to_enable():
    ui = Path(__file__).resolve().parents[1] / "ui"
    html = (ui / "index.html").read_text(encoding="utf-8")
    button = html[html.index('id="adminOpenBtn"') - 60 : html.index('id="adminOpenBtn"') + 40]
    assert " hidden" not in button
    off = html[html.index('id="adminOff"') : html.index('id="adminLoginForm"')]
    assert "SONIC_ADMIN_PASSWORD" in off and "Variables and secrets" in off
    js = (ui / "admin.js").read_text(encoding="utf-8")
    assert "openBtn.hidden" not in js and "off.hidden = false" in js


def test_sign_in_works_without_cookies_as_inside_the_hugging_face_iframe(client):
    """In the huggingface.co page the Space is a cross-site iframe and the browser
    drops its cookies: login said 200, then status said signed out. The page now
    sends the in-memory session token in a header instead."""
    r = client.post("/admin/login", json={"password": PASSWORD})
    token = r.json()["session"]
    client.cookies.clear()  # what the iframe's browser does
    assert client.get("/admin/status").json()["signed_in"] is False
    h = {admin.HEADER: token}
    assert client.get("/admin/status", headers=h).json()["signed_in"] is True
    rev = client.post("/admin/api-key/reveal", headers=h)
    assert rev.status_code == 200 and rev.json()["api_key"] == KEY
    assert client.post("/admin/api-key/reveal", headers={admin.HEADER: "forged"}).status_code == 401
    bad = client.post("/admin/api-key/reveal", headers={**h, "sec-fetch-site": "cross-site"})
    assert bad.status_code == 403
    client.post("/admin/logout", headers=h)
    assert client.post("/admin/api-key/reveal", headers=h).status_code == 401
    js = (Path(__file__).resolve().parents[1] / "ui" / "admin.js").read_text(encoding="utf-8")
    assert "X-Sonic-Admin-Session" in js and admin.HEADER == "X-Sonic-Admin-Session"

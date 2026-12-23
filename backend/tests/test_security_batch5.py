"""Regression tests for security batch 5: B-08..B-11, F-02 (backend side).

- B-08: 401 short-circuit responses carry the same security headers as
  normal responses (SecurityHeadersMiddleware is outermost).
- B-09: avatar upload sniffs magic bytes + PIL-decodes + re-encodes to
  PNG; forged content is 400 and leaves the stored avatar untouched.
- B-10: login failures / register attempts are rate-limited per IP and
  per account (429); successful logins are not counted; X-Forwarded-For
  is only trusted from configured proxies.
- B-11: 422 errors never echo password input; 5xx detail is sanitised
  centrally while 4xx business messages pass through unchanged.
"""

import io
import json
import uuid
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from src.api import auth as auth_api
from src.utils.avatar_image import AvatarImageError, validate_and_reencode_avatar
from src.utils.error_responses import (
    internal_server_error,
    sanitize_server_error_detail,
    sanitize_validation_errors,
)
from src.utils.ip import IPUtils
from src.utils.jwt import jwt_service

SECURITY_HEADERS = (
    "x-content-type-options",
    "x-frame-options",
    "referrer-policy",
    "strict-transport-security",
    "content-security-policy",
)


@pytest.fixture(scope="module")
def main_client():
    from src.main import app

    return TestClient(app, raise_server_exceptions=False)


# ---------------------------------------------------------------- B-08


def test_401_short_circuit_has_security_headers(main_client):
    resp = main_client.get("/api/v1/projects")
    assert resp.status_code == 401
    for header in SECURITY_HEADERS:
        assert header in resp.headers, header
    ok = main_client.get("/health")
    assert ok.status_code == 200
    for header in SECURITY_HEADERS:
        assert resp.headers[header] == ok.headers[header]


# ---------------------------------------------------------------- B-09


def _image_bytes(fmt="JPEG", size=(64, 48), color=(200, 30, 30)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


def test_avatar_reencode_real_image_to_png():
    out = validate_and_reencode_avatar(_image_bytes("JPEG", (1024, 768)), "image/jpeg")
    assert out.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(io.BytesIO(out)) as img:
        assert img.format == "PNG"
        assert max(img.size) <= 512


@pytest.mark.parametrize(
    "content,content_type",
    [
        (b"<?php system($_GET['c']); ?>", "image/png"),  # forged type
        (b"MZ" + b"\x00" * 128, "image/jpeg"),  # exe as jpeg
        (_image_bytes("PNG"), "image/jpeg"),  # real image, wrong declared type
        (_image_bytes("PNG")[:40], "image/png"),  # truncated
        (b"GIF89a" + b"\x00" * 32, "image/gif"),  # magic ok, undecodable
    ],
)
def test_avatar_rejects_forged_content(content, content_type):
    with pytest.raises(AvatarImageError):
        validate_and_reencode_avatar(content, content_type)


def test_avatar_rejects_oversized_dimensions():
    # 9000px wide but tiny file: dimension cap fires before full decode cost.
    with pytest.raises(AvatarImageError):
        validate_and_reencode_avatar(_image_bytes("PNG", (9000, 4)), "image/png")


class _FakeUserService:
    def __init__(self, user):
        self.user = user
        self.updates = []

    async def update_user(self, user_id, data):
        self.updates.append(dict(data))
        for key, value in data.items():
            setattr(self.user, key, value)
        return self.user


class _FakeDB:
    async def execute(self, *args, **kwargs):
        return SimpleNamespace(all=lambda: [])


def _fake_user():
    fields = dict.fromkeys(
        [
            "nickname",
            "phone",
            "bio",
            "gender",
            "birthday",
            "location",
            "website",
            "language",
            "timezone",
            "theme",
            "last_login_at",
            "last_login_ip",
            "password_updated_at",
            "created_at",
            "updated_at",
        ]
    )
    return SimpleNamespace(
        id=7,
        username="alice",
        email="alice@example.com",
        avatar="http://testserver/static/avatars/old.png",
        email_notifications=True,
        sms_notifications=False,
        push_notifications=False,
        mfa_enabled=False,
        failed_login_attempts=0,
        is_active=True,
        is_superuser=False,
        **fields,
    )


@pytest.fixture()
def avatar_client(tmp_path, monkeypatch):
    user = _fake_user()
    service = _FakeUserService(user)
    monkeypatch.setattr(auth_api, "AVATAR_DIR", tmp_path)
    app = FastAPI()
    app.include_router(auth_api.router, prefix="/api/v1/auth")
    app.dependency_overrides[auth_api.get_current_user] = lambda: user
    app.dependency_overrides[auth_api.get_user_service] = lambda: service
    app.dependency_overrides[auth_api.get_async_session] = lambda: _FakeDB()
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, user, service, tmp_path


def test_avatar_upload_forged_file_400_and_no_bad_url(avatar_client):
    client, user, service, tmp_path = avatar_client
    resp = client.post(
        "/api/v1/auth/profile/avatar",
        files={"file": ("shell.png", io.BytesIO(b"<?php evil(); ?>"), "image/png")},
    )
    assert resp.status_code == 400
    assert service.updates == []  # avatar URL never touched
    assert user.avatar.endswith("old.png")
    assert list(tmp_path.iterdir()) == []


def test_avatar_upload_real_image_reencoded_and_persisted(avatar_client):
    client, user, service, tmp_path = avatar_client
    resp = client.post(
        "/api/v1/auth/profile/avatar",
        files={"file": ("me.jpg", io.BytesIO(_image_bytes("JPEG")), "image/jpeg")},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is True
    assert body["avatar_url"].endswith(".png")
    stored = list(tmp_path.iterdir())
    assert len(stored) == 1
    assert stored[0].read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert user.avatar == body["avatar_url"]


# ---------------------------------------------------------------- B-10


class _FakeAuthService:
    def __init__(self, login_ok=False):
        self.login_ok = login_ok

    async def login(self, username, password, **kwargs):
        if not self.login_ok:
            return {"success": False, "message": "用户名或密码错误"}
        return {
            "success": True,
            "access_token": jwt_service.create_access_token({"sub": "1"}),
            "refresh_token": jwt_service.create_refresh_token({"sub": "1"}),
            "user": {"user_id": "1", "username": username},
        }

    async def register(self, **kwargs):
        return {"success": True, "message": "注册成功", "user_id": 1}


def _auth_client(service):
    app = FastAPI()
    app.include_router(auth_api.router, prefix="/api/v1/auth")
    app.dependency_overrides[auth_api.get_auth_service] = lambda: service
    return TestClient(app, raise_server_exceptions=False)


def test_login_failures_rate_limited_per_account(monkeypatch):
    monkeypatch.setenv("LOGIN_FAIL_ACCOUNT_MAX", "3")
    monkeypatch.setenv("LOGIN_FAIL_IP_MAX", "1000")
    username = f"victim-{uuid.uuid4().hex[:8]}"
    client = _auth_client(_FakeAuthService(login_ok=False))
    codes = [
        client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": "wrong-password"},
        ).status_code
        for _ in range(5)
    ]
    assert codes[:3] == [401, 401, 401]
    assert codes[3] == 429
    assert (
        "Retry-After"
        in client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": "wrong-password"},
        ).headers
    )


def test_successful_logins_not_rate_limited(monkeypatch):
    monkeypatch.setenv("LOGIN_FAIL_ACCOUNT_MAX", "3")
    monkeypatch.setenv("LOGIN_FAIL_IP_MAX", "1000")
    username = f"happy-{uuid.uuid4().hex[:8]}"
    client = _auth_client(_FakeAuthService(login_ok=True))
    for _ in range(6):
        resp = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": "correct-password"},
        )
        assert resp.status_code == 200


def test_register_rate_limited_per_email(monkeypatch):
    monkeypatch.setenv("REGISTER_EMAIL_MAX", "2")
    monkeypatch.setenv("REGISTER_IP_MAX", "1000")
    email = f"spam-{uuid.uuid4().hex[:8]}@example.com"
    client = _auth_client(_FakeAuthService())
    payload = {
        "username": "newuser1",
        "email": email,
        "password": "password-123",
        "confirm_password": "password-123",
        "captcha": "1234",
        "captcha_key": "k",
    }
    codes = [
        client.post("/api/v1/auth/register", json=payload).status_code for _ in range(3)
    ]
    assert codes == [200, 200, 429]


def test_rate_limit_can_be_disabled(monkeypatch):
    monkeypatch.setenv("AUTH_RATE_LIMIT_ENABLED", "false")
    monkeypatch.setenv("LOGIN_FAIL_ACCOUNT_MAX", "1")
    username = f"qa-{uuid.uuid4().hex[:8]}"
    client = _auth_client(_FakeAuthService(login_ok=False))
    for _ in range(4):
        resp = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": "wrong-password"},
        )
        assert resp.status_code == 401


def _request(peer, xff=None):
    headers = {"x-forwarded-for": xff} if xff else {}
    return SimpleNamespace(client=SimpleNamespace(host=peer), headers=headers)


def test_x_forwarded_for_ignored_from_untrusted_peer(monkeypatch):
    monkeypatch.delenv("TRUST_PROXY_HEADERS", raising=False)
    monkeypatch.delenv("TRUSTED_PROXIES", raising=False)
    assert IPUtils.get_client_ip(_request("203.0.113.9", "1.2.3.4")) == "203.0.113.9"


def test_x_forwarded_for_trusted_from_configured_proxy(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/8")
    monkeypatch.delenv("TRUST_PROXY_HEADERS", raising=False)
    assert (
        IPUtils.get_client_ip(_request("10.1.2.3", "198.51.100.7, 10.1.2.3"))
        == "198.51.100.7"
    )
    # Same header from outside the trusted range is still ignored.
    assert (
        IPUtils.get_client_ip(_request("203.0.113.9", "198.51.100.7")) == "203.0.113.9"
    )


# ---------------------------------------------------------------- B-11


def test_register_422_does_not_echo_password(main_client):
    # Override the DB-backed service dependency so validation (422) is
    # reached without a database; restored afterwards.
    from src.main import app

    app.dependency_overrides[auth_api.get_auth_service] = lambda: _FakeAuthService()
    try:
        _assert_register_422(main_client)
    finally:
        app.dependency_overrides.pop(auth_api.get_auth_service, None)


def _assert_register_422(main_client):
    secret = "Sup3rSecretValue!"
    resp = main_client.post(
        "/api/v1/auth/register",
        json={
            "username": "ab",  # too short -> 422
            "email": "not-an-email",
            "password": secret,
            "confirm_password": secret,
            "captcha": "1234",
            "captcha_key": "k",
        },
    )
    assert resp.status_code == 422
    assert secret not in resp.text
    for header in SECURITY_HEADERS:
        assert header in resp.headers


def test_sanitize_validation_errors_redacts_sensitive_input():
    errors = [
        {
            "loc": ("body", "password"),
            "msg": "too short",
            "type": "x",
            "input": "hunter2",
        },
        {"loc": ("body", "username"), "msg": "too short", "type": "x", "input": "ab"},
        {
            "loc": ("body",),
            "msg": "bad",
            "type": "x",
            "input": {"username": "alice", "password": "hunter2"},
        },
    ]
    cleaned = sanitize_validation_errors(errors)
    assert "input" not in cleaned[0]
    assert cleaned[1]["input"] == "ab"  # non-sensitive kept for UX
    assert cleaned[2]["input"] == {"username": "alice", "password": "***"}


def test_sanitize_server_error_detail():
    assert sanitize_server_error_detail("sql error near ...", 500) == "服务器内部错误"
    assert "未配置" in sanitize_server_error_detail("OPENAI_API_KEY 未配置: sk-x", 503)
    assert (
        sanitize_server_error_detail("connect failed: db.internal", 503)
        == "服务器内部错误"
    )
    cleaned = sanitize_server_error_detail(
        {
            "message": "头像上传失败",
            "detail": "db exploded",
            "code": 500,
            "error_code": "INTERNAL_SERVER_ERROR",
        },
        500,
    )
    assert cleaned == {
        "message": "头像上传失败",
        "code": 500,
        "error_code": "INTERNAL_SERVER_ERROR",
    }


def test_http_exception_handler_sanitises_5xx_keeps_4xx():
    import asyncio

    from src.main import http_exception_handler

    request = SimpleNamespace(url=SimpleNamespace(path="/api/v1/x"))
    resp = asyncio.run(
        http_exception_handler(
            request, HTTPException(status_code=500, detail="SELECT * FROM users; boom")
        )
    )
    assert resp.status_code == 500
    assert b"SELECT" not in resp.body
    assert json.loads(resp.body)["detail"] == "服务器内部错误"

    resp = asyncio.run(
        http_exception_handler(
            request, internal_server_error("业务处理失败", "internal db detail")
        )
    )
    body = json.loads(resp.body)
    assert body["detail"]["message"] == "业务处理失败"
    assert "internal db detail" not in resp.body.decode()

    resp = asyncio.run(
        http_exception_handler(
            request, HTTPException(status_code=400, detail="用户名已存在")
        )
    )
    assert resp.status_code == 400
    assert json.loads(resp.body)["detail"] == "用户名已存在"

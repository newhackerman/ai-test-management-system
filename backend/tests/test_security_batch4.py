"""Regression tests for security batch 4: B-06, F-01.

- B-06: rich-text fields (project / requirement description,
  acceptance criteria) are sanitised server-side before storage, so a
  stored ``<script>`` / event-handler / ``javascript:`` payload reads
  back inert while safe formatting survives.
- F-01: login sets the refresh token as an HttpOnly cookie scoped to
  /api/v1/auth; browser clients (CSRF custom header) never receive it
  in the JSON body, script clients still do.  Cookie refresh/logout
  require the CSRF header; body-token refresh and Bearer logout keep
  working for scripts.  Logout revokes the session and clears the
  cookie, after which cookie refresh is rejected.

The auth router is mounted on a bare FastAPI app with a fake
AuthService (real JWTs via jwt_service, in-memory session set), so no
database or running instance is touched.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import auth as auth_api
from src.utils.auth_cookies import REFRESH_COOKIE_NAME
from src.utils.html_sanitize import _sanitize_fallback, sanitize_rich_text
from src.utils.jwt import jwt_service

CSRF = {"X-Requested-With": "XMLHttpRequest"}
XSS_PAYLOADS = [
    "<script>alert(1)</script>hello",
    '<img src=x onerror="alert(1)">hello',
    '<a href="javascript:alert(1)">click</a>',
    '<svg onload="alert(1)"></svg>hello',
    '<iframe src="https://evil.example"></iframe>hello',
    '<p onclick="alert(1)">hello</p>',
]


# ---------------------------------------------------------------- B-06


@pytest.mark.parametrize("payload", XSS_PAYLOADS)
def test_sanitize_rich_text_neutralises_payloads(payload):
    for cleaned in (sanitize_rich_text(payload), _sanitize_fallback(payload)):
        lowered = cleaned.lower()
        assert "<script" not in lowered
        assert "onerror" not in lowered
        assert "onclick" not in lowered
        assert "onload" not in lowered
        assert "javascript:" not in lowered
        assert "<iframe" not in lowered
        assert "<svg" not in lowered


def test_sanitize_rich_text_keeps_safe_formatting_and_text():
    cleaned = sanitize_rich_text(
        "<p><strong>bold</strong> <u>under</u> "
        '<a href="https://example.com">link</a></p>'
    )
    assert "<strong>bold</strong>" in cleaned
    assert "<u>under</u>" in cleaned
    assert 'href="https://example.com"' in cleaned
    assert sanitize_rich_text(None) is None
    assert "plain text" in sanitize_rich_text("plain text")


def test_project_description_sanitised_on_create_and_update():
    from src.schemas.project import CreateProjectRequest, UpdateProjectRequest

    created = CreateProjectRequest(
        project_name="p",
        description="<script>alert(1)</script>desc",
        project_type="BUSINESS_SYSTEM",
        planned_start_date="2026-01-01",
        planned_end_date="2026-02-01",
        project_manager_id=1,
    )
    assert "<script" not in created.description
    assert "desc" in created.description

    updated = UpdateProjectRequest(
        description='<img src=x onerror="alert(1)">desc'
    )
    assert "onerror" not in updated.description


def test_requirement_rich_text_sanitised_on_create_and_update():
    from src.schemas.requirement import RequirementCreate, RequirementUpdate

    created = RequirementCreate(
        project_id=1,
        title="t",
        description="<script>alert(1)</script>d",
        acceptance_criteria='<a href="javascript:alert(1)">a</a>',
        requirement_type="FUNCTIONAL",
    )
    assert "<script" not in created.description
    assert "javascript:" not in created.acceptance_criteria

    updated = RequirementUpdate(description='<svg onload="alert(1)"></svg>d')
    assert "onload" not in updated.description
    assert "<svg" not in updated.description


# ---------------------------------------------------------------- F-01


class _FakeAuthService:
    """In-memory stand-in honouring the real service's contract."""

    def __init__(self):
        self.active_sessions = set()
        self._counter = 0

    async def login(self, username, password, **kwargs):
        self._counter += 1
        sid = f"session-{self._counter}"
        self.active_sessions.add(sid)
        return {
            "success": True,
            "access_token": jwt_service.create_access_token(
                {"sub": "1", "sid": sid}
            ),
            "refresh_token": jwt_service.create_refresh_token(
                {"sub": "1", "sid": sid}
            ),
            "user": {"user_id": "1", "username": username},
        }

    async def refresh_token(self, refresh_token):
        payload = jwt_service.verify_token(refresh_token)
        if (
            not payload
            or payload.get("type") != "refresh"
            or payload.get("sid") not in self.active_sessions
        ):
            return {"success": False, "message": "会话已失效，请重新登录"}
        return {
            "success": True,
            "access_token": jwt_service.create_access_token(
                {"sub": payload["sub"], "sid": payload["sid"]}
            ),
        }

    async def logout(self, user_id, session_id=None, all_devices=False):
        if all_devices:
            self.active_sessions.clear()
        elif session_id:
            self.active_sessions.discard(session_id)
        return {"success": True, "message": "登出成功"}


@pytest.fixture()
def client_and_service():
    service = _FakeAuthService()
    app = FastAPI()
    app.include_router(auth_api.router, prefix="/api/v1/auth")
    app.dependency_overrides[auth_api.get_auth_service] = lambda: service
    with TestClient(app) as client:
        yield client, service


def _login(client, headers=None):
    return client.post(
        "/api/v1/auth/login",
        json={"username": "alice", "password": "whatever-123"},
        headers=headers or {},
    )


def test_browser_login_sets_httponly_cookie_and_hides_refresh_in_body(
    client_and_service,
):
    client, _ = client_and_service
    resp = _login(client, headers=CSRF)
    assert resp.status_code == 200
    body = resp.json()
    assert body["access_token"]
    assert body["refresh_token"] is None

    set_cookie = resp.headers["set-cookie"]
    assert f"{REFRESH_COOKIE_NAME}=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "Path=/api/v1/auth" in set_cookie
    assert "SameSite=lax" in set_cookie
    assert "Max-Age=" in set_cookie
    # Plain-HTTP test client: Secure must be off or browsers drop it.
    assert "Secure" not in set_cookie
    assert client.cookies.get(REFRESH_COOKIE_NAME)


def test_script_login_still_receives_refresh_in_body(client_and_service):
    client, _ = client_and_service
    resp = _login(client)  # no CSRF header => script/API client
    assert resp.status_code == 200
    assert resp.json()["refresh_token"]
    assert f"{REFRESH_COOKIE_NAME}=" in resp.headers["set-cookie"]


def test_cookie_refresh_requires_csrf_header(client_and_service):
    client, _ = client_and_service
    _login(client, headers=CSRF)

    forged = client.post("/api/v1/auth/refresh", json={})
    assert forged.status_code == 403

    ok = client.post("/api/v1/auth/refresh", json={}, headers=CSRF)
    assert ok.status_code == 200
    assert ok.json()["access_token"]
    # Cookie is re-issued (Max-Age renewal) on cookie refresh.
    assert f"{REFRESH_COOKIE_NAME}=" in ok.headers["set-cookie"]


def test_body_refresh_still_works_for_scripts(client_and_service):
    client, _ = client_and_service
    refresh = _login(client).json()["refresh_token"]
    client.cookies.clear()
    resp = client.post(
        "/api/v1/auth/refresh", json={"refresh_token": refresh}
    )
    assert resp.status_code == 200
    assert resp.json()["access_token"]


def test_logout_clears_cookie_and_revokes_session(client_and_service):
    client, service = client_and_service
    access = _login(client, headers=CSRF).json()["access_token"]
    refresh_cookie = client.cookies.get(REFRESH_COOKIE_NAME)
    assert refresh_cookie

    resp = client.post(
        "/api/v1/auth/logout",
        headers={**CSRF, "Authorization": f"Bearer {access}"},
    )
    assert resp.status_code == 200
    set_cookie = resp.headers["set-cookie"]
    assert f"{REFRESH_COOKIE_NAME}=" in set_cookie
    assert "Max-Age=0" in set_cookie or "expires=" in set_cookie.lower()
    assert service.active_sessions == set()

    # Even replaying the old cookie value cannot refresh any more.
    client.cookies.set(REFRESH_COOKIE_NAME, refresh_cookie, path="/api/v1/auth")
    replay = client.post("/api/v1/auth/refresh", json={}, headers=CSRF)
    assert replay.status_code == 401
    # Failed cookie refresh clears the dead cookie.
    assert f"{REFRESH_COOKIE_NAME}=" in replay.headers["set-cookie"]


def test_cookie_only_logout_requires_csrf_and_revokes(client_and_service):
    client, service = client_and_service
    _login(client, headers=CSRF)  # access token "expired"/discarded

    forged = client.post("/api/v1/auth/logout")
    assert forged.status_code == 403
    assert service.active_sessions  # not revoked by the forged request

    ok = client.post("/api/v1/auth/logout", headers=CSRF)
    assert ok.status_code == 200
    assert service.active_sessions == set()


def test_logout_without_credentials_is_401(client_and_service):
    client, _ = client_and_service
    resp = client.post("/api/v1/auth/logout", headers=CSRF)
    assert resp.status_code == 401
    assert f"{REFRESH_COOKIE_NAME}=" in resp.headers["set-cookie"]


def test_refresh_without_any_token_is_400(client_and_service):
    client, _ = client_and_service
    resp = client.post("/api/v1/auth/refresh", json={}, headers=CSRF)
    assert resp.status_code == 400

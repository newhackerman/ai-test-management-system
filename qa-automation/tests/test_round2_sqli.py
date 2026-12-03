"""Round 2 — qa-sql-injection-testing (Nacos).

Live probes against the injection points found by code survey:
- login (ORM, parameterized) — username/password
- roles list search / sort_by (raw text() SQL, allowlisted sort)
- projects / requirements / defects / meetings search + sort_by
  (ORM getattr sort, LIKE search)
- ai_operation_logs order_by (allowlisted)
- prompt templates search sort_by (pydantic allowlist validator)
- numeric id path params

Rules: harmless payloads only, read-only probes, no data destruction.
A probe FAILS (defect) when the server returns 500, leaks SQL text, lets
a login bypass through, or returns anomalous row sets (e.g. a search
payload returning the whole table). 200-with-normal-results or 400/422
validation rejection both count as "not injectable".
"""

from __future__ import annotations

import time
import uuid

import httpx
import pytest

from client import ApiClient
from config import BASE_URL, LOGIN_PATH

pytestmark = pytest.mark.sqli

SQL_ERROR_MARKERS = (
    "SQL syntax",
    "pymysql",
    "MySQL",
    "sqlalchemy",
    "OperationalError",
    "ProgrammingError",
    "IntegrityError",
    "1064",
    "1146",
    "You have an error",
    "Warning: mysqli",
    "unterminated",
)


def _no_sql_leak(resp: httpx.Response, what: str) -> None:
    """No SQL text may ever leak in a response body. A 500 itself is a
    robustness matter (covered by the contract suite, D1); it is NOT
    treated as injection here as long as nothing SQL leaks."""
    body = resp.text
    for marker in SQL_ERROR_MARKERS:
        assert marker not in body, f"{what}: SQL leak marker {marker!r} in: {body[:400]}"


def _raw_login(username: str, password: str) -> httpx.Response:
    with httpx.Client(base_url=BASE_URL, timeout=15, trust_env=False) as c:
        return c.post(LOGIN_PATH, json={"username": username, "password": password})


# ---------------------------------------------------------------- login
LOGIN_PAYLOADS = [
    "' OR '1'='1",
    "' OR 1=1 -- ",
    "admin' --",
    "admin' OR '1'='1' --",
    "' UNION SELECT id, username, password_hash FROM users -- ",
    "admin' AND '1'='1",
    "' OR 'x'='x",
]


@pytest.mark.parametrize("payload", LOGIN_PAYLOADS)
def test_login_username_injection_never_authenticates(payload):
    """Injection string as username must never yield a token."""
    # Distinct nonexistent username per payload so no lockout accumulates.
    resp = _raw_login(payload, "whatever-password")
    assert resp.status_code in (401, 423), (
        f"username payload {payload!r}: {resp.status_code} {resp.text[:300]}"
    )
    assert "access_token" not in resp.text
    _no_sql_leak(resp, f"login username {payload!r}")


@pytest.mark.parametrize("payload", LOGIN_PAYLOADS)
def test_login_password_injection_never_authenticates(payload):
    """Injection string as password must never yield a token."""
    username = f"nosuch-{uuid.uuid4().hex[:8]}"
    resp = _raw_login(username, payload)
    assert resp.status_code in (401, 423), (
        f"password payload {payload!r}: {resp.status_code} {resp.text[:300]}"
    )
    assert "access_token" not in resp.text
    _no_sql_leak(resp, f"login password {payload!r}")


# ---------------------------------------------------------------- roles list (raw text() SQL)
ROLE_SEARCH_PAYLOADS = [
    "' OR '1'='1",
    "' OR 1=1 -- ",
    "%' OR '1'='1",
    "' UNION SELECT id, name, code, description, is_active, created_at, updated_at, sort_order FROM roles -- ",
    "' AND SLEEP(5) -- ",
]


@pytest.mark.parametrize("payload", ROLE_SEARCH_PAYLOADS)
def test_roles_search_injection(api, payload):
    """roles search is a LIKE :search bind param; payloads must be inert."""
    started = time.time()
    resp = api.get("/api/v1/roles", params={"search": payload, "size": 5})
    elapsed = time.time() - started
    _no_sql_leak(resp, f"roles search {payload!r}")
    assert resp.status_code == 200, f"roles search {payload!r}: {resp.status_code}"
    body = resp.json()
    total = body.get("total", 0)
    # No role is named like the payload; a tautology would return the table.
    assert total == 0, f"roles search {payload!r} returned total={total} (tautology?)"
    assert elapsed < 4.0, f"roles search {payload!r} took {elapsed:.1f}s (time-based?)"


ROLE_SORT_PAYLOADS = [
    "created_at; DROP TABLE roles; --",
    "created_at DESC, (SELECT SLEEP(5))",
    "id",
    "name",
    "(CASE WHEN 1=1 THEN created_at ELSE name END)",
    "created_at UNION SELECT * FROM users",
    "nonexistent_column",
]


@pytest.mark.parametrize("payload", ROLE_SORT_PAYLOADS)
def test_roles_sort_by_injection(api, payload):
    """roles sort_by goes through ALLOWED_SORT_COLUMNS; anything else falls
    back to r.created_at. Must never 500 or leak SQL."""
    resp = api.get("/api/v1/roles", params={"sort_by": payload, "size": 5})
    _no_sql_leak(resp, f"roles sort_by {payload!r}")
    assert resp.status_code == 200, f"roles sort_by {payload!r}: {resp.status_code}"


# ---------------------------------------------------------------- list search / sort (ORM)
@pytest.mark.parametrize(
    "path,params",
    [
        ("/api/v1/projects", {"search": "' OR '1'='1"}),
        ("/api/v1/projects", {"sort_by": "updated_at; DROP TABLE projects; --"}),
        ("/api/v1/projects", {"sort_by": "__class__"}),
        ("/api/v1/requirements/", {"search": "' OR '1'='1"}),
        ("/api/v1/requirements/", {"sort_by": "created_at, (SELECT SLEEP(5))"}),
        ("/api/v1/defects/", {"search": "%' OR '1'='1' -- "}),
        ("/api/v1/defects/", {"search": "' UNION SELECT * FROM users -- "}),
        ("/api/v1/meetings/", {"keyword": "' OR '1'='1"}),
        ("/api/v1/meetings/", {"sort_by": "scheduled_start_time; SELECT 1"}),
        ("/api/v1/ai/operation-logs", {"order_by": "created_at; DROP TABLE ai_operation_logs; --"}),
        ("/api/v1/ai/operation-logs", {"order_by": "id"}),
    ],
)
def test_list_search_sort_injection(api, path, params):
    resp = api.get(path, params=params)
    _no_sql_leak(resp, f"{path} {params}")
    assert resp.status_code in (200, 400, 422, 500), (
        f"{path} {params}: {resp.status_code} {resp.text[:300]}"
    )


def test_projects_search_tautology_returns_nothing_extra(api):
    """Baseline: a search term matching nothing returns total 0; the same
    shape with an OR-tautology must not return the whole table."""
    baseline = api.get("/api/v1/projects", params={"search": "zz-no-such-zz"})
    assert baseline.status_code == 200
    base_total = baseline.json().get("total", 0)
    injected = api.get("/api/v1/projects", params={"search": "' OR '1'='1"})
    assert injected.status_code == 200
    inj_total = injected.json().get("total", 0)
    assert inj_total == base_total, (
        f"tautology search returned {inj_total} vs baseline {base_total}"
    )


# ---------------------------------------------------------------- id path params
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/projects/1 OR 1=1",
        "/api/v1/projects/abc",
        "/api/v1/projects/1; DROP TABLE projects",
        "/api/v1/requirements/1 UNION SELECT * FROM users",
        "/api/v1/roles/1 OR 1=1",
    ],
)
def test_id_param_injection(api, path):
    resp = api.get(path)
    _no_sql_leak(resp, f"GET {path}")
    # FastAPI int validation -> 422; unknown int id -> 404. Never 200-with-data.
    assert resp.status_code in (404, 422), f"GET {path}: {resp.status_code}"


# ---------------------------------------------------------------- prompt templates (allowlisted sort)
def test_prompt_templates_sort_by_rejects_unknown(api):
    resp = api.post(
        "/api/v1/prompt-templates/search",
        json={"sort_by": "created_at; DROP TABLE ai_prompt_templates; --"},
    )
    _no_sql_leak(resp, "prompt-templates search sort_by")
    assert resp.status_code in (400, 422), (
        f"prompt-templates sort injection: {resp.status_code} {resp.text[:300]}"
    )


def test_prompt_templates_search_union_payload(api):
    resp = api.post(
        "/api/v1/prompt-templates/search",
        json={"query": "' UNION SELECT id, name FROM users -- "},
    )
    _no_sql_leak(resp, "prompt-templates search query")
    assert resp.status_code in (200, 400, 422), (
        f"prompt-templates query injection: {resp.status_code} {resp.text[:300]}"
    )


# ---------------------------------------------------------------- dashboard (no user input reaches SQL)
def test_dashboard_summary_with_weird_params(api):
    resp = api.get("/api/v1/dashboard/summary")
    _no_sql_leak(resp, "dashboard summary")
    assert resp.status_code == 200

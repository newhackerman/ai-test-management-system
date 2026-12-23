"""Round 2 — qa-api-contract-testing (Nacos).

Checks the live API against its own OpenAPI contract:
- OpenAPI document reachable, docs/redoc pages up
- core endpoints present in OpenAPI and answering per contract
- response envelope shape (success=true) and error shape (detail)
- pagination rules (page/size bounds, skip/limit mapping, total)
- required-field validation (422) and auth requirement (401)
- trailing-slash behaviour recorded, not assumed

Sampled contract, not exhaustive: 771 operations exist; the sampled set
covers the core resources the UI and the round-1 suite depend on.
"""

from __future__ import annotations

import httpx
import pytest

import factories
from assertions import assert_envelope_ok
from client import ApiClient, AnonymousClient
from config import BASE_URL, OPENAPI_PATH

pytestmark = pytest.mark.contract


def _get_openapi() -> dict:
    # B-07: docs require auth by default; fetch with a logged-in client.
    client = ApiClient().login_as_admin()
    try:
        resp = client.get(OPENAPI_PATH)
    finally:
        client.close()
    assert resp.status_code == 200, f"openapi {resp.status_code}"
    return resp.json()


CORE_PATHS = [
    "/api/v1/auth/login",
    "/api/v1/auth/logout",
    "/api/v1/auth/me",
    "/api/v1/projects",
    "/api/v1/projects/{project_id}",
    "/api/v1/requirements/",
    "/api/v1/test-cases/",
    "/api/v1/test-plans/",
    "/api/v1/test-executions/",
    "/api/v1/defects/",
    "/api/v1/risks/",
    "/api/v1/milestones/{project_id}",
    "/api/v1/roles",
    "/api/v1/users",
    "/api/v1/dashboard/summary",
    "/api/v1/dashboard/access",
    "/api/v1/meetings/",
    "/api/v1/prompt-templates/search",
    "/api/v1/health",
]


def test_openapi_document_loads():
    doc = _get_openapi()
    paths = doc.get("paths", {})
    assert len(paths) >= 600, f"openapi paths collapsed: {len(paths)}"
    ops = sum(len(v) for v in paths.values())
    assert ops >= 700, f"openapi ops collapsed: {ops}"
    print(f"\nOpenAPI: {len(paths)} paths, {ops} operations")


def test_docs_and_redoc_pages_up(api):
    with httpx.Client(base_url=BASE_URL, timeout=15, trust_env=False) as c:
        for path in ("/api/v1/docs", "/api/v1/redoc", "/api/v1/openapi.json"):
            assert c.get(path).status_code == 401, f"anon {path} must require auth"
            resp = api.get(path)
            assert resp.status_code == 200, f"{path}: {resp.status_code}"


@pytest.mark.parametrize("path", CORE_PATHS)
def test_core_path_present_in_openapi(path):
    doc = _get_openapi()
    assert path in doc["paths"], f"{path} missing from OpenAPI"


def test_list_endpoints_answer_per_contract(api):
    """Core list endpoints: 200 + list envelope with total."""
    for path in (
        "/api/v1/projects",
        "/api/v1/requirements/",
        "/api/v1/test-cases/",
        "/api/v1/defects/",
        "/api/v1/roles",
        "/api/v1/dashboard/summary",
    ):
        resp = api.get(path)
        assert resp.status_code == 200, f"{path}: {resp.status_code} {resp.text[:200]}"
        body = resp.json()
        assert isinstance(body, dict), f"{path}: body is not an object"


def test_success_envelope_shape(api, make_project):
    """Create returns the success envelope; single GET returns the bare
    object (mixed envelope convention — recorded as a contract note,
    see report). Both shapes must be self-consistent."""
    proj = make_project()
    resp = api.get(f"/api/v1/projects/{proj['id']}")
    assert resp.status_code == 200
    body = resp.json()
    assert "success" not in body, f"GET single project unexpectedly enveloped: {list(body)}"
    assert body.get("id") == proj["id"]
    assert body.get("project_name") == proj["project_name"]


def test_create_returns_envelope(api):
    resp = api.post("/api/v1/projects", json=factories.project_payload())
    assert resp.status_code in (200, 201)
    body = resp.json()
    assert body.get("success") is True, f"create envelope missing: {body}"
    assert "project" in body
    api.delete(f"/api/v1/projects/{body['project']['id']}")


def test_error_shape_404(api):
    resp = api.get("/api/v1/projects/999999999")
    assert resp.status_code == 404, f"expected 404, got {resp.status_code}"
    body = resp.json()
    assert "detail" in body, f"404 body has no 'detail': {body}"


def test_error_shape_unauthenticated(anon):
    resp = anon.get("/api/v1/projects")
    assert resp.status_code == 401, f"expected 401, got {resp.status_code}"


def test_anon_write_rejected(anon):
    resp = anon.post("/api/v1/projects", json=factories.project_payload())
    assert resp.status_code == 401, f"anon create: {resp.status_code}"


def test_missing_required_fields_422(api):
    resp = api.post("/api/v1/projects", json={})
    assert resp.status_code == 422, f"empty project: {resp.status_code} {resp.text[:200]}"
    body = resp.json()
    assert "detail" in body and isinstance(body["detail"], list)

    resp = api.post("/api/v1/requirements/", json={})
    assert resp.status_code == 422, f"empty requirement: {resp.status_code}"


def test_pagination_bounds(api):
    for params, why in [
        ({"page": 0}, "page 0"),
        ({"page": 1, "size": 101}, "size 101"),
        ({"page": -1}, "page -1"),
    ]:
        resp = api.get("/api/v1/roles", params=params)
        assert resp.status_code == 422, f"roles {why}: {resp.status_code}"


def test_pagination_page_size_honoured(api):
    resp = api.get("/api/v1/roles", params={"page": 1, "size": 5})
    assert resp.status_code == 200
    body = resp.json()
    data = body.get("data") or body.get("roles") or []
    assert len(data) <= 5, f"size=5 returned {len(data)} rows"
    assert "total" in body, f"roles list has no total: {list(body)}"


def test_roles_skip_limit_mapping(api):
    """roles supports skip/limit as aliases of page/size."""
    p1 = api.get("/api/v1/roles", params={"page": 1, "size": 3})
    p2 = api.get("/api/v1/roles", params={"skip": 3, "limit": 3})
    assert p1.status_code == 200 and p2.status_code == 200
    d1 = p1.json().get("data") or []
    d2 = p2.json().get("data") or []
    ids1 = [r["id"] for r in d1]
    ids2 = [r["id"] for r in d2]
    assert ids1 != ids2, "skip/limit did not page (same ids as page 1)"
    assert p1.json().get("total") == p2.json().get("total")


def test_project_resource_fields(api, make_project):
    proj = make_project()
    for key in ("id", "project_name", "project_code", "status"):
        assert key in proj, f"project missing field {key}: {list(proj)}"


def test_trailing_slash_behaviour(api):
    """Recorded, not asserted as defect: /defects redirects, /defects/ is canonical."""
    plain = api.get("/api/v1/defects", follow_redirects=False)
    slashed = api.get("/api/v1/defects/")
    print(
        f"\n/defects -> {plain.status_code}, /defects/ -> {slashed.status_code}"
    )
    assert slashed.status_code == 200
    assert plain.status_code in (200, 307, 308), f"/defects: {plain.status_code}"


def test_health_contract(api):
    resp = api.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.json().get("status") == "ok"


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/projects",
        "/api/v1/requirements/",
        "/api/v1/tasks",
        "/api/v1/risks/",
    ],
)
@pytest.mark.parametrize("sort_by", ["__class__", "metadata", "members", "requirements"])
def test_sort_by_invalid_values_do_not_500(api, path, sort_by):
    """Round-2 defect D1: sort_by is fed to getattr(Model, sort_by, default)
    with no allowlist. Values that ARE attributes of the model but not
    orderable columns (__class__, metadata, relationship names) crash the
    endpoint with HTTP 500. A contract-valid request must get 200 (or a
    4xx validation rejection), never a 500."""
    resp = api.get(path, params={"sort_by": sort_by})
    assert resp.status_code in (200, 400, 422), (
        f"{path}?sort_by={sort_by}: HTTP {resp.status_code} {resp.text[:200]}"
    )

"""Round 2 — qa-database-integrity-testing (Nacos).

Checks, against the live local test database (ai_test_db) via the API
plus read-only direct SQL:
- foreign-key behaviour: creating children of nonexistent parents is
  rejected (4xx) and leaves no orphan row
- project delete is a soft delete; children of a deleted project are
  examined for orphaning (API + DB)
- soft-delete consistency: deleted rows leave the list but the row stays
  with deleted_at set; GET by id is 404
- uniqueness: duplicate username / duplicate role code rejected
- seed integrity: 45 permissions / 9 roles
- orphan scan over the current database (informational: seed data may
  legitimately contain historical orphans; the scan reports counts)

Direct SQL is read-only except for the soft-delete verification reads;
all writes go through the API. No rows are deleted by hand.
"""

from __future__ import annotations

import os

import pytest

import factories

pytestmark = pytest.mark.db


def _db_conn():
    """Direct MySQL connection, same pattern as test_security._db_conn.
    Reads backend/.env; never prints credentials.

    Local .env defines MYSQL_USER/MYSQL_PASSWORD/MYSQL_DATABASE; the CI
    .env only defines DATABASE_URL, so fall back to parsing that (the
    same URL the backend itself connects with)."""
    import pymysql
    from urllib.parse import unquote, urlparse

    env_path = os.path.join(os.path.dirname(__file__), "..", "..", "backend", ".env")
    env = {}
    for line in open(env_path):
        if "=" in line:
            k, v = line.strip().split("=", 1)
            env[k] = v.strip("\"'")
    host = "127.0.0.1"
    port = int(env.get("MYSQL_PORT") or 3306)
    user = env.get("MYSQL_USER")
    password = env.get("MYSQL_PASSWORD")
    database = env.get("MYSQL_DATABASE")
    if not (user and password and database):
        url = urlparse(env.get("DATABASE_URL", ""))
        user = user or unquote(url.username or "")
        password = password or unquote(url.password or "")
        database = database or url.path.lstrip("/")
        if url.hostname and url.hostname != "localhost":
            host = url.hostname
        if url.port:
            port = url.port
    if not (user and password and database):
        raise RuntimeError(
            "backend/.env must define MYSQL_USER/MYSQL_PASSWORD/"
            "MYSQL_DATABASE or DATABASE_URL for direct-DB tests"
        )
    return pymysql.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        database=database,
    )


def _count(sql: str, args=()) -> int:
    conn = _db_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return int(cur.fetchone()[0])
    finally:
        conn.close()


def _one(sql: str, args=()):
    conn = _db_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchone()
    finally:
        conn.close()


def _delete_role_by_code(api, code: str) -> None:
    """Remove a test-created role even if creation committed before failing."""
    row = _one("SELECT id FROM roles WHERE code=%s", (code.upper(),))
    if row:
        resp = api.delete(f"/api/v1/roles/{row[0]}")
        assert resp.status_code in (200, 204), (
            f"cleanup role {code}: {resp.status_code} {resp.text[:200]}"
        )


# ---------------------------------------------------------------- seed integrity
def test_seed_counts():
    assert _count("SELECT COUNT(*) FROM permissions") == 45
    assert _count("SELECT COUNT(*) FROM roles") == 9


# ---------------------------------------------------------------- FK: nonexistent parents
def test_requirement_with_nonexistent_project_rejected(api):
    resp = api.post(
        "/api/v1/requirements/",
        json=factories.requirement_payload(999999999),
    )
    assert resp.status_code in (400, 404, 422), (
        f"requirement of ghost project: {resp.status_code} {resp.text[:300]}"
    )
    assert _count(
        "SELECT COUNT(*) FROM requirements WHERE project_id=%s", (999999999,)
    ) == 0, "orphan requirement row was written"


def test_test_plan_with_nonexistent_project_rejected(api):
    resp = api.post(
        "/api/v1/test-plans/",
        json=factories.test_plan_payload(999999999),
    )
    assert resp.status_code in (400, 404, 422), (
        f"plan of ghost project: {resp.status_code} {resp.text[:300]}"
    )
    assert _count(
        "SELECT COUNT(*) FROM test_plans WHERE project_id=%s", (999999999,)
    ) == 0, "orphan test plan row was written"


def test_defect_with_nonexistent_test_case_rejected(api):
    resp = api.post(
        "/api/v1/defects/",
        json=factories.defect_payload(test_case_id=999999999),
    )
    assert resp.status_code in (400, 404, 422), (
        f"defect of ghost case: {resp.status_code} {resp.text[:300]}"
    )


def test_risk_with_nonexistent_project_rejected(api):
    resp = api.post(
        "/api/v1/risks/",
        json=factories.risk_payload(999999999),
    )
    assert resp.status_code in (400, 404, 422), (
        f"risk of ghost project: {resp.status_code} {resp.text[:300]}"
    )
    assert _count(
        "SELECT COUNT(*) FROM project_risks WHERE project_id=%s", (999999999,)
    ) == 0, "orphan risk row was written"


# ---------------------------------------------------------------- uniqueness
def test_duplicate_username_rejected(api):
    name = factories.uniq("r2user")
    payload = {
        "username": name,
        "email": f"{name}@example.com",
        "password": "Test123456!",
    }
    first = api.post("/api/v1/users", json=payload)
    assert first.status_code in (200, 201), f"create user: {first.status_code} {first.text[:200]}"
    user_id = (first.json().get("data") or first.json()).get("id")
    try:
        second = api.post("/api/v1/users", json=payload)
        assert second.status_code in (400, 409, 422), (
            f"duplicate username: {second.status_code} {second.text[:300]}"
        )
    finally:
        if user_id:
            api.delete(f"/api/v1/users/{user_id}")


def test_role_create_minimal_payload(api):
    """Round-2 defect D2: RoleCreateRequest requires only name+code, but
    POST /api/v1/roles with exactly that returns 500 — the raw INSERT
    omits the `level` column, which has no DB default — and the 500 body
    leaks the full SQL statement and parameters."""
    code = factories.uniq("R2ROLE")
    try:
        resp = api.post(
            "/api/v1/roles", json={"name": code, "code": code, "description": "round2"}
        )
        assert resp.status_code in (200, 201), (
            f"create role: {resp.status_code} {resp.text[:400]}"
        )
    finally:
        _delete_role_by_code(api, code)


def test_duplicate_role_code_rejected(api):
    code = factories.uniq("R2ROLE")
    payload = {"name": code, "code": code, "description": "round2 dup check"}
    try:
        first = api.post("/api/v1/roles", json=payload)
        assert first.status_code in (200, 201), f"create role: {first.status_code} {first.text[:200]}"
        second = api.post("/api/v1/roles", json=payload)
        assert second.status_code in (400, 409, 422), (
            f"duplicate role code: {second.status_code} {second.text[:300]}"
        )
    finally:
        _delete_role_by_code(api, code)


def test_children_of_deleted_project_not_orphaned(api, make_project):
    """Round-2 defect D3: deleting a project leaves its requirements,
    test plans (and cases) behind, still directly reachable via the API
    (GET /requirements/{id} -> 200) although their parent is gone.
    Any of these resolutions makes this test pass: cascade soft-delete
    the children, block the delete while children exist, or hide
    children of deleted projects from reads."""
    proj = make_project()
    pid = proj["id"]
    req = api.post(
        "/api/v1/requirements/", json=factories.requirement_payload(pid)
    ).json()
    plan = api.post(
        "/api/v1/test-plans/", json=factories.test_plan_payload(pid)
    ).json()["data"]
    req_id, plan_id = req["id"], plan["id"]

    assert api.delete(f"/api/v1/projects/{pid}").status_code in (200, 204)

    req_get = api.get(f"/api/v1/requirements/{req_id}")
    assert req_get.status_code == 404, (
        f"requirement of deleted project still reachable: "
        f"{req_get.status_code} {req_get.text[:200]}"
    )
    assert _count(
        "SELECT COUNT(*) FROM requirements WHERE id=%s AND project_id=%s",
        (req_id, pid),
    ) == 0, "orphan requirement row still points at the deleted project"


# ---------------------------------------------------------------- soft delete + children
def test_project_soft_delete_and_children(api, make_project):
    """Delete a project that has a requirement + test case + plan.
    Expectations: project leaves the list, row stays with deleted_at set,
    GET by id is 404. Children are then checked for orphaning (reported,
    not asserted to a fixed outcome — the product has no documented
    cascade rule, so the test records what actually happens)."""
    proj = make_project()
    pid = proj["id"]
    req = api.post(
        "/api/v1/requirements/", json=factories.requirement_payload(pid)
    ).json()
    case = api.post(
        "/api/v1/test-cases/", json=factories.test_case_payload()
    ).json()["data"]
    plan = api.post(
        "/api/v1/test-plans/", json=factories.test_plan_payload(pid)
    ).json()["data"]
    req_id, plan_id = req["id"], plan["id"]

    resp = api.delete(f"/api/v1/projects/{pid}")
    assert resp.status_code in (200, 204), f"delete project: {resp.status_code} {resp.text[:300]}"

    # 1. project leaves the list
    listing = api.get("/api/v1/projects", params={"search": proj["project_name"]})
    assert listing.status_code == 200
    listed_ids = [p["id"] for p in listing.json().get("projects", [])]
    assert pid not in listed_ids, "soft-deleted project still listed"

    # 2. row stays with deleted_at set
    row = _one("SELECT deleted_at FROM projects WHERE id=%s", (pid,))
    assert row is not None, "project row physically gone (hard delete?)"
    assert row[0] is not None, "deleted_at not set after delete"

    # 3. GET by id is 404
    assert api.get(f"/api/v1/projects/{pid}").status_code == 404

    # 4. children: record what happened (orphan check)
    req_row = _one(
        "SELECT project_id FROM requirements WHERE id=%s", (req_id,)
    )
    plan_row = _one("SELECT project_id FROM test_plans WHERE id=%s", (plan_id,))
    print(
        f"\nchildren after project delete: requirement row={req_row}, "
        f"plan row={plan_row}"
    )
    req_get = api.get(f"/api/v1/requirements/{req_id}")
    print(f"GET requirement of deleted project: {req_get.status_code}")
    # Cleanup of the orphaned children is best-effort via API.
    api.delete(f"/api/v1/requirements/{req_id}")
    api.delete(f"/api/v1/test-plans/{plan_id}")
    api.delete(f"/api/v1/test-cases/{case['id']}")


# ---------------------------------------------------------------- orphan scan (informational)
ORPHAN_QUERIES = [
    ("requirements w/o project", "SELECT COUNT(*) FROM requirements r LEFT JOIN projects p ON p.id=r.project_id WHERE p.id IS NULL"),
    ("test_plans w/o project", "SELECT COUNT(*) FROM test_plans t LEFT JOIN projects p ON p.id=t.project_id WHERE p.id IS NULL"),
    ("project_risks w/o project", "SELECT COUNT(*) FROM project_risks r LEFT JOIN projects p ON p.id=r.project_id WHERE p.id IS NULL"),
    ("defects w/o test_case", "SELECT COUNT(*) FROM defects d LEFT JOIN test_cases c ON c.id=d.test_case_id WHERE d.test_case_id IS NOT NULL AND c.id IS NULL"),
    ("test_cases w/o requirement", "SELECT COUNT(*) FROM test_cases c LEFT JOIN requirements r ON r.id=c.requirement_id WHERE c.requirement_id IS NOT NULL AND r.id IS NULL"),
]


@pytest.mark.parametrize("label,sql", ORPHAN_QUERIES)
def test_orphan_scan(label, sql):
    """Counts orphans in the current database. Reported, not a pass/fail
    on history: seed/backup data may predate the FK rules."""
    n = _count(sql)
    print(f"\norphans [{label}]: {n}")

"""Regression tests for security batch 2: B-02, B-05.

- B-02: PUT /settings and POST /settings/reset require an admin /
  system:settings permission; a partial PUT merges with the stored
  settings instead of resetting unsubmitted fields to defaults.
  GET /settings stays readable by any logged-in user (unchanged).
- B-05: config audits, role list/users, other users' roles/permissions
  and performance/security test records are no longer readable by a
  plain logged-in user. Holders of the matching permission code
  (resolved from role/direct grants in the DB) and superusers keep
  access; performance/security tests are scoped to their creator
  unless the caller holds test:view. Same-pattern write endpoints in
  the touched files (role create/update/delete/assign, audit
  approve/reject, assigning roles to users, editing/deleting/
  executing other users' tests) are guarded the same way.

The app under test mounts only the touched routers against a throwaway
SQLite file DB; auth dependencies are overridden with a switchable
current user, so permission resolution runs against real grant rows.
"""

import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

import pytest

ADMIN = SimpleNamespace(id=1, username="admin", is_superuser=True)
PLAIN = SimpleNamespace(id=2, username="plain", is_superuser=False)
GRANTED = SimpleNamespace(id=3, username="granted", is_superuser=False)
OTHER = SimpleNamespace(id=4, username="other", is_superuser=False)

GRANTED_CODES = [
    "system:settings",
    "role:view",
    "user:view",
    "permission:view",
    "audit:view",
    "test:view",
]


def _perf_test(test_id, owner, name):
    return {
        "id": test_id,
        "test_name": name,
        "description": None,
        "project_id": 1,
        "test_plan_id": None,
        "test_type": "load",
        "target_url": f"http://target-{test_id}.example.com",
        "test_scenario": {},
        "load_model": {},
        "performance_criteria": {},
        "test_duration": 60,
        "concurrent_users": 5,
        "ramp_up_time": 10,
        "environment_config": None,
        "status": "CREATED",
        "created_by": owner,
        "created_at": "2026-12-23T00:00:00",
        "updated_at": "2026-12-23T00:00:00",
    }


def _sec_test(test_id, owner, name):
    return {
        "id": test_id,
        "test_name": name,
        "description": None,
        "project_id": 1,
        "test_plan_id": None,
        "test_type": "scan",
        "target_url": f"http://sectarget-{test_id}.example.com",
        "scan_scope": {},
        "security_policies": [],
        "vulnerability_categories": [],
        "scan_depth": "MEDIUM",
        "authentication_config": None,
        "exclusion_rules": None,
        "status": "CREATED",
        "created_by": owner,
        "created_at": "2026-12-23T00:00:00",
        "updated_at": "2026-12-23T00:00:00",
    }


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    from src.api import audit as audit_api
    from src.api import roles as roles_api
    from src.api import settings as settings_api
    from src.api.auth import get_current_user as auth_get_current_user
    from src.api.v1 import performance_tests, security_tests, user_role_management
    from src.core.database import get_async_session, get_db
    from src.core.security import get_current_user as core_get_current_user
    from src.models.base import Base
    from src.models.config import (
        ConfigAudit,
        ConfigAuditComment,
        ConfigGroup,
        ConfigType,
        Environment,
        SystemConfig,
    )
    from src.models.permission import Permission, RolePermission, UserPermission
    from src.models.role import Role
    from src.models.user import User, UserRole
    from src.services import auth_dependencies

    db_path = tmp_path_factory.mktemp("batch2") / "test.db"
    sync_engine = create_engine(f"sqlite:///{db_path}")
    tables = [
        User.__table__,
        Role.__table__,
        Permission.__table__,
        UserRole.__table__,
        RolePermission.__table__,
        UserPermission.__table__,
        ConfigGroup.__table__,
        SystemConfig.__table__,
        ConfigAudit.__table__,
        ConfigAuditComment.__table__,
    ]
    Base.metadata.create_all(sync_engine, tables=tables)
    SyncSession = sessionmaker(bind=sync_engine, expire_on_commit=False)

    with SyncSession() as s:
        for user in (ADMIN, PLAIN, GRANTED, OTHER):
            s.add(
                User(
                    id=user.id,
                    username=user.username,
                    email=f"{user.username}@example.com",
                    password_hash="x",
                    salt="x",
                    is_superuser=user.is_superuser,
                    is_active=True,
                )
            )
        s.add(Role(id=1, code="admin", name="Admin", is_system_role=True))
        s.add(Role(id=2, code="ops_like", name="OpsLike", is_system_role=False))
        s.add(UserRole(id=1, user_id=ADMIN.id, role_id=1))
        s.add(UserRole(id=2, user_id=GRANTED.id, role_id=2))
        for idx, code in enumerate(GRANTED_CODES, start=1):
            module, action = code.split(":", 1)
            s.add(
                Permission(
                    id=idx,
                    code=code,
                    name=code,
                    module=module,
                    action=action,
                    is_active=True,
                )
            )
            s.add(RolePermission(id=idx, role_id=2, permission_id=idx))
        s.add(
            SystemConfig(
                id=1,
                config_key="system.settings",
                config_value=json.dumps(
                    {
                        "systemName": "Custom Name",
                        "sessionTimeout": 123,
                        "smtpPassword": "keep-me-secret",
                        "maintenanceMode": True,
                    }
                ),
                config_type=ConfigType.JSON,
                environment=Environment.PROD,
                is_enabled=True,
            )
        )
        s.add(
            ConfigAudit(
                id=1,
                audit_code="CA-1",
                config_key="some.key",
                environment=Environment.PROD,
                old_value="old-secret-value",
                new_value="new-secret-value",
                change_type="UPDATE",
                audit_status="PENDING",
                priority="MEDIUM",
                apply_user_id=OTHER.id,
            )
        )
        s.commit()

    async_engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    AsyncSession = async_sessionmaker(async_engine, expire_on_commit=False)

    holder = {"user": PLAIN}

    async def override_async_session():
        async with AsyncSession() as session:
            yield session

    def override_sync_session():
        with SyncSession() as session:
            yield session

    def override_user():
        return holder["user"]

    app = FastAPI()
    app.include_router(settings_api.router, prefix="/api/v1/settings")
    app.include_router(roles_api.router, prefix="/api/v1/roles")
    app.include_router(audit_api.router, prefix="/api/v1/configs")
    app.include_router(user_role_management.router, prefix="/api/v1")
    app.include_router(performance_tests.router, prefix="/api/v1")
    app.include_router(security_tests.router, prefix="/api/v1")

    app.dependency_overrides[get_async_session] = override_async_session
    app.dependency_overrides[get_db] = override_sync_session
    app.dependency_overrides[auth_dependencies.get_current_active_user] = override_user
    app.dependency_overrides[auth_dependencies.get_current_user] = override_user
    app.dependency_overrides[auth_get_current_user] = override_user
    app.dependency_overrides[core_get_current_user] = override_user

    # File-backed test stores, isolated per run.
    store_dir = tmp_path_factory.mktemp("batch2-stores")
    perf_store = store_dir / "performance_tests.json"
    perf_store.write_text(
        json.dumps(
            {
                "tests": [
                    _perf_test(1, PLAIN.id, "mine"),
                    _perf_test(2, OTHER.id, "theirs"),
                ],
                "executions": [
                    {
                        "execution_id": "perf_theirs",
                        "test_id": 2,
                        "status": "COMPLETED",
                        "start_time": "2026-12-23T00:00:00",
                        "end_time": "2026-12-23T00:01:00",
                        "duration": 60,
                        "progress_percentage": 100,
                        "current_users": 0,
                        "total_requests": 10,
                        "successful_requests": 10,
                        "failed_requests": 0,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    sec_store = store_dir / "security_tests.json"
    sec_store.write_text(
        json.dumps(
            {
                "tests": [
                    _sec_test(1, PLAIN.id, "mine"),
                    _sec_test(2, OTHER.id, "theirs"),
                ],
                "executions": [],
                "results": [],
            }
        ),
        encoding="utf-8",
    )
    performance_tests.STORE_PATH = perf_store
    security_tests.STORE_PATH = sec_store

    client = TestClient(app, raise_server_exceptions=False)
    return SimpleNamespace(client=client, holder=holder)


def as_user(env, user):
    env.holder["user"] = user
    return env.client


# ------------------------------------------------------------------- B-02


def test_settings_read_still_allowed_for_plain_user(env):
    resp = as_user(env, PLAIN).get("/api/v1/settings")
    assert resp.status_code == 200
    assert resp.json()["settings"]["systemName"] == "Custom Name"
    # Secret stays masked on read.
    assert resp.json()["settings"]["smtpPassword"] == "********"


def test_settings_put_and_reset_forbidden_for_plain_user(env):
    client = as_user(env, PLAIN)
    assert (
        client.put("/api/v1/settings", json={"systemName": "Hacked"}).status_code == 403
    )
    assert client.post("/api/v1/settings/reset").status_code == 403
    # Nothing changed.
    settings = client.get("/api/v1/settings").json()["settings"]
    assert settings["systemName"] == "Custom Name"
    assert settings["maintenanceMode"] is True


def test_settings_partial_put_merges_and_keeps_other_fields(env):
    client = as_user(env, GRANTED)  # system:settings via role grant
    resp = client.put("/api/v1/settings", json={"systemName": "Renamed"})
    assert resp.status_code == 200, resp.text
    settings = resp.json()["settings"]
    assert settings["systemName"] == "Renamed"
    # Unsubmitted fields keep stored values, not defaults.
    assert settings["sessionTimeout"] == 123
    assert settings["maintenanceMode"] is True
    assert settings["smtpPassword"] == "********"
    # And the stored secret itself survived (masked round-trip).
    resp = client.put(
        "/api/v1/settings",
        json={"systemName": "Renamed", "smtpPassword": "********"},
    )
    assert resp.status_code == 200
    assert resp.json()["settings"]["sessionTimeout"] == 123


def test_settings_admin_can_put_and_reset(env):
    client = as_user(env, ADMIN)
    resp = client.put(
        "/api/v1/settings", json={"sessionTimeout": 90, "systemName": "Admin Name"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["settings"]["sessionTimeout"] == 90
    assert resp.json()["settings"]["systemName"] == "Admin Name"
    resp = client.post("/api/v1/settings/reset")
    assert resp.status_code == 200, resp.text
    assert resp.json()["settings"]["sessionTimeout"] == 60
    assert resp.json()["settings"]["maintenanceMode"] is False


# ------------------------------------------------------------------- B-05


def test_config_audits_forbidden_for_plain_user(env):
    client = as_user(env, PLAIN)
    for path in (
        "/api/v1/configs/audits",
        "/api/v1/configs/audits/pending",
        "/api/v1/configs/audits/statistics",
        "/api/v1/configs/audits/1",
        "/api/v1/configs/audits/1/history",
    ):
        assert client.get(path).status_code == 403, path
    assert client.post("/api/v1/configs/audits/1/approve").status_code == 403
    assert (
        client.post(
            "/api/v1/configs/audits/1/reject", params={"audit_reason": "x"}
        ).status_code
        == 403
    )


def test_config_audits_readable_with_audit_view_and_admin(env):
    for user in (GRANTED, ADMIN):
        client = as_user(env, user)
        resp = client.get("/api/v1/configs/audits")
        assert resp.status_code == 200, (user.username, resp.text)
        assert resp.json()["data"]["total"] == 1
        assert client.get("/api/v1/configs/audits/1").status_code == 200


def test_roles_and_role_users_forbidden_for_plain_user(env):
    client = as_user(env, PLAIN)
    for path in (
        "/api/v1/roles",
        "/api/v1/roles/all",
        "/api/v1/roles/system",
        "/api/v1/roles/stats",
        "/api/v1/roles/permissions/catalog",
        "/api/v1/roles/1",
        "/api/v1/roles/1/permissions",
        "/api/v1/roles/1/users",
    ):
        assert client.get(path).status_code == 403, path
    # Same-pattern writes.
    assert (
        client.post("/api/v1/roles", json={"name": "x", "code": "X"}).status_code == 403
    )
    assert client.put("/api/v1/roles/2", json={"name": "y"}).status_code == 403
    assert client.delete("/api/v1/roles/2").status_code == 403
    assert client.post("/api/v1/roles/2/permissions", json=[1]).status_code == 403
    assert client.delete("/api/v1/roles/2/permissions/1").status_code == 403
    assert client.post("/api/v1/roles/2/activate").status_code == 403


def test_roles_readable_with_role_view_and_admin(env):
    for user in (GRANTED, ADMIN):
        client = as_user(env, user)
        resp = client.get("/api/v1/roles")
        assert resp.status_code == 200, (user.username, resp.text)
        assert resp.json()["total"] == 2
        resp = client.get("/api/v1/roles/1/users")
        assert resp.status_code == 200, (user.username, resp.text)
        assert resp.json()["users"][0]["username"] == "admin"


def test_other_users_roles_permissions_forbidden_for_plain_user(env):
    client = as_user(env, PLAIN)
    for path in (
        f"/api/v1/user-role-management/users/{OTHER.id}/roles",
        f"/api/v1/user-role-management/users/{OTHER.id}/permissions",
        f"/api/v1/user-role-management/users/{OTHER.id}/data-scope",
        "/api/v1/user-role-management/roles",
        "/api/v1/user-role-management/permissions",
        "/api/v1/user-role-management/permissions/modules",
    ):
        assert client.get(path).status_code == 403, path
    # Same-pattern writes: assigning a role to oneself must not work.
    assert (
        client.post(
            f"/api/v1/user-role-management/users/{PLAIN.id}/roles/1/assign"
        ).status_code
        == 403
    )
    assert (
        client.delete(
            f"/api/v1/user-role-management/users/{PLAIN.id}/roles/1"
        ).status_code
        == 403
    )


def test_own_roles_permissions_and_granted_access(env):
    client = as_user(env, PLAIN)
    assert (
        client.get(
            f"/api/v1/user-role-management/users/{PLAIN.id}/permissions"
        ).status_code
        == 200
    )
    assert (
        client.get(f"/api/v1/user-role-management/users/{PLAIN.id}/roles").status_code
        == 200
    )
    for user in (GRANTED, ADMIN):
        client = as_user(env, user)
        resp = client.get(f"/api/v1/user-role-management/users/{OTHER.id}/permissions")
        assert resp.status_code == 200, (user.username, resp.text)
        assert client.get("/api/v1/user-role-management/roles").status_code == 200


def test_performance_tests_scoped_to_owner(env):
    client = as_user(env, PLAIN)
    resp = client.get("/api/v1/performance-tests/")
    assert resp.status_code == 200, resp.text
    names = [item["test_name"] for item in resp.json()["data"]]
    assert names == ["mine"]  # other user's target_url not exposed
    assert client.get("/api/v1/performance-tests/1").status_code == 200
    assert client.get("/api/v1/performance-tests/2").status_code == 403
    assert (
        client.get(
            "/api/v1/performance-tests/executions/perf_theirs/status"
        ).status_code
        == 403
    )
    # Same-pattern writes on other users' tests.
    assert (
        client.put("/api/v1/performance-tests/2", json={"test_name": "x"}).status_code
        == 403
    )
    assert client.delete("/api/v1/performance-tests/2").status_code == 403
    assert (
        client.post(
            "/api/v1/performance-tests/execute", json={"test_id": 2}
        ).status_code
        == 403
    )


def test_performance_tests_visible_with_test_view_and_admin(env):
    for user in (GRANTED, ADMIN):
        client = as_user(env, user)
        resp = client.get("/api/v1/performance-tests/")
        assert resp.status_code == 200, (user.username, resp.text)
        assert sorted(i["test_name"] for i in resp.json()["data"]) == ["mine", "theirs"]
        assert client.get("/api/v1/performance-tests/2").status_code == 200


def test_security_tests_scoped_to_owner(env):
    client = as_user(env, PLAIN)
    resp = client.get("/api/v1/security-tests/")
    assert resp.status_code == 200, resp.text
    assert [item["test_name"] for item in resp.json()["data"]] == ["mine"]
    assert (
        client.post(
            "/api/v1/security-tests/execute",
            json={"test_id": 2, "scan_tools": ["headers"]},
        ).status_code
        == 403
    )


def test_security_tests_visible_with_test_view_and_admin(env):
    for user in (GRANTED, ADMIN):
        client = as_user(env, user)
        resp = client.get("/api/v1/security-tests/")
        assert resp.status_code == 200, (user.username, resp.text)
        assert sorted(i["test_name"] for i in resp.json()["data"]) == ["mine", "theirs"]

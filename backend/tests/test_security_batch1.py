"""Regression tests for security batch 1: B-01, B-12, B-07.

- B-01: no built-in default admin password in seed scripts / README;
  initial password comes from ADMIN_PASSWORD or is randomly generated
  and printed exactly once.
- B-12: .env.example uses JWT_SECRET_KEY (the name the code reads);
  production refuses to start without a real JWT secret; the default
  DATABASE_URL carries no password, with MYSQL_* fallback assembly.
- B-07: OpenAPI docs require auth by default; explicit
  DOCS_REQUIRE_AUTH=false (local dev) re-opens them.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent

SEED_FILES = [
    "backend/src/scripts/init_db.py",
    "backend/src/scripts/init_permissions.py",
    "backend/src/scripts/simple_init.py",
    "backend/src/scripts/init_data.py",
    "init_database.py",
    "ops/rebuild_db.py",
]

# A literal password handed to hash_password / create_user / a
# "password": "..." dict entry / an env-default fallback.
LITERAL_PASSWORD_RE = re.compile(
    r"""hash_password\(\s*["']"""
    r"""|password\s*=\s*["']"""
    r"""|["']password["']\s*:\s*["']"""
    r"""|environ\.get\(\s*["']ADMIN_PASSWORD["']\s*,\s*["'][^"']+["']"""
    r"""|print\(\s*["'][^"']*密码[:：]\s*[A-Za-z0-9]"""
    r"""|print\(\s*["'][^"']*admin / [A-Za-z0-9]"""
)


# ---------------------------------------------------------------- B-01


def test_seed_scripts_have_no_hardcoded_password():
    for rel in SEED_FILES:
        text = (REPO_DIR / rel).read_text(encoding="utf-8")
        assert not LITERAL_PASSWORD_RE.search(text), f"hardcoded password in {rel}"
        assert "resolve_initial_admin_password" in text, rel


def test_readme_publishes_no_default_password():
    readme = (REPO_DIR / "README.md").read_text(encoding="utf-8")
    assert "没有内置默认密码" in readme
    assert not re.search(r"默认账户：`admin` / `[^`]+`", readme)


def test_initial_password_from_env(monkeypatch):
    from src.utils.initial_credentials import resolve_initial_admin_password

    monkeypatch.setenv("ADMIN_PASSWORD", "Env-Provided-Pass-123!")
    password, generated = resolve_initial_admin_password()
    assert password == "Env-Provided-Pass-123!"
    assert generated is False


def test_initial_password_generated_when_env_missing(monkeypatch):
    from src.utils import initial_credentials
    from src.utils.initial_credentials import resolve_initial_admin_password

    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.setattr(initial_credentials, "_password_from_dotenv", lambda: "")
    first, generated = resolve_initial_admin_password()
    second, _ = resolve_initial_admin_password()
    assert generated is True
    assert first != second
    assert len(first) >= 16
    # Default complexity policy: upper + lower + digit + symbol.
    assert re.search(r"[A-Z]", first)
    assert re.search(r"[a-z]", first)
    assert re.search(r"[0-9]", first)
    assert re.search(r"[^A-Za-z0-9]", first)


def test_initial_password_from_backend_dotenv(monkeypatch, tmp_path):
    from src.utils.initial_credentials import resolve_initial_admin_password

    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / ".env").write_text(
        "ADMIN_PASSWORD=Dotenv-Pass-123!\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    password, generated = resolve_initial_admin_password()
    assert password == "Dotenv-Pass-123!"
    assert generated is False


def test_announce_prints_generated_password_once(capsys):
    from src.utils.initial_credentials import announce_initial_admin_password

    announce_initial_admin_password("Generated-Pass-123!", True)
    out = capsys.readouterr().out
    assert out.count("Generated-Pass-123!") == 1

    announce_initial_admin_password("Env-Pass-123!", False)
    out = capsys.readouterr().out
    assert "Env-Pass-123!" not in out


# ---------------------------------------------------------------- B-12


def _settings(**kwargs):
    from src.core.config import Settings

    kwargs.setdefault("_env_file", None)
    return Settings(**kwargs)


def test_env_example_uses_jwt_secret_key_name():
    text = (BACKEND_DIR / ".env.example").read_text(encoding="utf-8")
    assert re.search(r"(?m)^JWT_SECRET_KEY=", text)
    assert not re.search(r"(?m)^SECRET_KEY=", text)
    assert re.search(r"(?m)^DOCS_REQUIRE_AUTH=true", text)


def test_production_without_jwt_secret_refuses_to_start():
    with pytest.raises(Exception):
        _settings(ENVIRONMENT="production", JWT_SECRET_KEY="")


def test_production_with_placeholder_jwt_secret_refuses_to_start():
    with pytest.raises(Exception):
        _settings(
            ENVIRONMENT="production",
            JWT_SECRET_KEY="your-super-secret-key-change-in-production",
        )


def test_production_with_short_jwt_secret_refuses_to_start():
    with pytest.raises(Exception):
        _settings(ENVIRONMENT="prod", JWT_SECRET_KEY="too-short")


def test_production_with_real_jwt_secret_starts():
    settings = _settings(ENVIRONMENT="production", JWT_SECRET_KEY="x" * 40)
    assert settings.JWT_SECRET_KEY == "x" * 40


def test_development_without_jwt_secret_gets_random_key():
    first = _settings(ENVIRONMENT="development", JWT_SECRET_KEY="")
    second = _settings(ENVIRONMENT="development", JWT_SECRET_KEY="")
    assert len(first.JWT_SECRET_KEY) >= 32
    assert first.JWT_SECRET_KEY != second.JWT_SECRET_KEY


def test_legacy_secret_key_env_name_still_accepted(monkeypatch):
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    settings = _settings(SECRET_KEY="y" * 40)
    assert settings.JWT_SECRET_KEY == "y" * 40


def test_default_database_url_has_no_password(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    settings = _settings()
    authority = settings.DATABASE_URL.split("://", 1)[1].split("@")[0]
    assert ":" not in authority


def test_database_url_assembled_from_mysql_env(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    settings = _settings(
        MYSQL_USER="dbuser",
        MYSQL_PASSWORD="db-pass",
        MYSQL_DATABASE="appdb",
        MYSQL_PORT=3307,
    )
    assert settings.DATABASE_URL == (
        "mysql+asyncmy://dbuser:db-pass@127.0.0.1:3307/appdb"
    )


def test_explicit_database_url_wins_over_mysql_env():
    settings = _settings(
        DATABASE_URL="sqlite:///:memory:",
        MYSQL_PASSWORD="db-pass",
    )
    assert settings.DATABASE_URL == "sqlite:///:memory:"


# ---------------------------------------------------------------- B-07


def test_docs_require_auth_by_default():
    assert _settings().DOCS_REQUIRE_AUTH is True


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient

    from src.main import app

    # No context manager: lifespan (DB init) must not run in unit tests.
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(
    "path", ["/api/v1/docs", "/api/v1/redoc", "/api/v1/openapi.json"]
)
def test_docs_endpoints_reject_anonymous(client, path):
    assert client.get(path).status_code == 401


def test_docs_endpoints_allow_authenticated(client):
    from src.api.auth import get_current_user
    from src.main import app
    from src.utils.jwt import create_access_token

    app.dependency_overrides[get_current_user] = lambda: object()
    try:
        token = create_access_token({"sub": "1"})
        headers = {"Authorization": f"Bearer {token}"}
        for path in ("/api/v1/docs", "/api/v1/redoc", "/api/v1/openapi.json"):
            assert client.get(path, headers=headers).status_code == 200, path
    finally:
        app.dependency_overrides.pop(get_current_user, None)


def test_docs_public_only_with_explicit_opt_out():
    """DOCS_REQUIRE_AUTH=false (local dev) re-opens the docs anonymously."""
    code = (
        "from fastapi.testclient import TestClient\n"
        "from src.main import app\n"
        "c = TestClient(app, raise_server_exceptions=False)\n"
        "print(c.get('/api/v1/openapi.json').status_code)\n"
        "print(c.get('/api/v1/docs').status_code)\n"
    )
    env = {
        **os.environ,
        "DOCS_REQUIRE_AUTH": "false",
        "DATABASE_URL": "sqlite:///:memory:",
        "JWT_SECRET_KEY": "unit-test-only-jwt-secret-0123456789abcdef",
        "ENVIRONMENT": "test",
        "PYTHONPATH": str(BACKEND_DIR),
    }
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().splitlines()[-2:] == ["200", "200"]

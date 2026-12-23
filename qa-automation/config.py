"""Framework settings (env-overridable). No secrets are committed here:
the admin password comes from QA_ADMIN_PASSWORD, or ADMIN_PASSWORD in
the gitignored backend/.env (the same value the seed scripts use).
There is no built-in default password (B-01)."""
import os

BASE_URL = os.environ.get("QA_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
FRONTEND_URL = os.environ.get("QA_FRONTEND_URL", "http://localhost:3000").rstrip("/")
ADMIN_USER = os.environ.get("QA_ADMIN_USER", "admin")
def _admin_password_from_backend_env() -> str:
    env_path = os.path.join(os.path.dirname(__file__), "..", "backend", ".env")
    try:
        with open(env_path, encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("ADMIN_PASSWORD="):
                    return line.strip().split("=", 1)[1].strip("\"'")
    except OSError:
        pass
    return ""


ADMIN_PASSWORD = os.environ.get("QA_ADMIN_PASSWORD") or _admin_password_from_backend_env()
LOGIN_PATH = os.environ.get("QA_LOGIN_PATH", "/api/v1/auth/login")
LOGOUT_PATH = os.environ.get("QA_LOGOUT_PATH", "/api/v1/auth/logout")
HEALTH_PATH = os.environ.get("QA_HEALTH_PATH", "/api/v1/health")
TIMEOUT = float(os.environ.get("QA_TIMEOUT", "15"))

# Auth and envelope shape switches (template 2026-11-08 optimisation).
# This project uses the defaults: bearer auth, access_token top-level,
# success envelope, OpenAPI document served, React #root container.
AUTH_SCHEME = os.environ.get("QA_AUTH_SCHEME", "bearer").strip().lower()
TOKEN_FIELD = os.environ.get("QA_TOKEN_FIELD", "access_token")
REFRESH_FIELD = os.environ.get("QA_REFRESH_FIELD", "refresh_token")
API_KEY = os.environ.get("QA_API_KEY", "")
API_KEY_HEADER = os.environ.get("QA_API_KEY_HEADER", "X-API-Key")
ENVELOPE = os.environ.get("QA_ENVELOPE", "success").strip().lower()
HAS_OPENAPI = os.environ.get("QA_HAS_OPENAPI", "1") == "1"
DOCS_PATH = os.environ.get("QA_DOCS_PATH", "/api/v1/docs")
OPENAPI_PATH = os.environ.get("QA_OPENAPI_PATH", "/api/v1/openapi.json")
APP_ROOT = os.environ.get("QA_APP_ROOT", "#root")

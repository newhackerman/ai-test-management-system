"""Initial-admin credential resolution for seed / init scripts (B-01).

There is intentionally NO built-in default admin password anywhere in
the repository. Seed scripts resolve the initial password as follows:

1. ``ADMIN_PASSWORD`` environment variable, if set (recommended for
   automated deployments: put it in the gitignored ``backend/.env``
   and export it, or pass it via the process environment / CI secret).
2. Otherwise a fresh random password is generated with ``secrets``
   and printed exactly once by :func:`announce_initial_admin_password`
   so the operator can record it and change it after first login.

The generated password satisfies the default password policy
(upper + lower + digit + symbol, >= 8 chars).
"""

import os
import secrets
import string
from pathlib import Path

ENV_VAR = "ADMIN_PASSWORD"


def _password_from_dotenv() -> str:
    """Read ADMIN_PASSWORD from a gitignored .env, if present.

    Checked locations: ``./.env``, ``./backend/.env`` and the
    ``backend/.env`` next to this package, so seed scripts behave the
    same whether launched from the repo root or from ``backend/``.
    """
    candidates = [
        Path.cwd() / ".env",
        Path.cwd() / "backend" / ".env",
        Path(__file__).resolve().parents[2] / ".env",
    ]
    for path in candidates:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            if line.startswith(f"{ENV_VAR}="):
                value = line.split("=", 1)[1].strip().strip("\"'")
                if value:
                    return value
    return ""


def generate_initial_password(length: int = 16) -> str:
    """Generate a random password meeting the default complexity policy."""
    pools = [
        string.ascii_lowercase,
        string.ascii_uppercase,
        string.digits,
        "!@#$%^&*",
    ]
    chars = [secrets.choice(pool) for pool in pools]
    alphabet = "".join(pools)
    chars.extend(secrets.choice(alphabet) for _ in range(max(0, length - len(chars))))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def resolve_initial_admin_password() -> tuple[str, bool]:
    """Return ``(password, generated)``.

    ``generated`` is True when no ``ADMIN_PASSWORD`` was provided and a
    random password was created (the caller must announce it once).
    """
    from_env = os.environ.get(ENV_VAR, "").strip() or _password_from_dotenv()
    if from_env:
        return from_env, False
    return generate_initial_password(), True


def announce_initial_admin_password(password: str, generated: bool) -> None:
    """Tell the operator how to log in, printing a generated password once."""
    if generated:
        print("=" * 60)
        print("初始管理员密码（随机生成，仅此一次显示，请立即保存并在首次登录后修改）:")
        print(f"  admin / {password}")
        print("=" * 60)
    else:
        print(f"初始管理员密码取自环境变量 {ENV_VAR}（不在此显示）。")

"""Refresh-token cookie handling (F-01).

The browser flow keeps the refresh token exclusively in an HttpOnly
cookie so page script (and therefore any XSS) cannot read or exfiltrate
it; the short-lived access token lives only in frontend memory.  The
cookie is scoped to ``/api/v1/auth`` so it is sent only to the refresh
and logout endpoints, never to the general API surface.

Non-browser clients (qa-automation, scripts) are unaffected: login
still returns the refresh token in the JSON body unless the request
carries the browser CSRF header (see below), and ``Authorization:
Bearer`` remains the API authentication mechanism.

CSRF: cookie-authenticated refresh/logout additionally require the
custom ``X-Requested-With: XMLHttpRequest`` header.  A cross-site
simple request cannot set custom headers, and setting one triggers a
CORS preflight that only whitelisted origins pass; combined with
``SameSite=Lax`` (configurable) this blocks forged refresh/logout.
Requests that authenticate with a Bearer token or a body-supplied
refresh token are not cookie-authenticated and need no CSRF header,
which keeps existing script clients working unchanged.
"""

from __future__ import annotations

import os
from typing import Optional

from fastapi import Request, Response

REFRESH_COOKIE_NAME = "ai_test_refresh_token"
REFRESH_COOKIE_PATH = "/api/v1/auth"
CSRF_HEADER_NAME = "x-requested-with"
CSRF_HEADER_VALUE = "xmlhttprequest"


def _env_bool(name: str) -> Optional[bool]:
    raw = os.getenv(name)
    if raw is None:
        return None
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _settings_value(name: str):
    try:
        from ..core.config import get_settings

        return getattr(get_settings(), name, None)
    except Exception:
        return None


def cookie_secure(request: Optional[Request] = None) -> bool:
    """Secure flag: explicit env wins; otherwise on in production and
    whenever the request itself arrived over HTTPS (directly or via a
    trusted proxy header), off for plain-HTTP local development so the
    cookie is not silently dropped by the browser."""
    explicit = _env_bool("REFRESH_COOKIE_SECURE")
    if explicit is None:
        configured = _settings_value("REFRESH_COOKIE_SECURE")
        if isinstance(configured, bool):
            explicit = configured
    if explicit is not None:
        return explicit
    environment = os.getenv("ENVIRONMENT") or str(_settings_value("ENVIRONMENT") or "")
    if environment.strip().lower() in ("production", "prod"):
        return True
    if request is not None:
        if request.url.scheme == "https":
            return True
        forwarded = request.headers.get("x-forwarded-proto", "")
        if forwarded.split(",")[0].strip().lower() == "https":
            return True
    return False


def cookie_samesite() -> str:
    """SameSite policy from ``REFRESH_COOKIE_SAMESITE`` (default lax).

    Cross-site deployments (frontend and API on different sites) need
    ``none``; browsers only accept that together with ``Secure``, so
    callers must pair it with HTTPS / ``REFRESH_COOKIE_SECURE=1``.
    """
    raw = (
        (
            os.getenv("REFRESH_COOKIE_SAMESITE")
            or str(_settings_value("REFRESH_COOKIE_SAMESITE") or "lax")
        )
        .strip()
        .lower()
    )
    return raw if raw in ("lax", "strict", "none") else "lax"


def _refresh_max_age_seconds() -> int:
    try:
        from ..core.config import get_settings

        days = int(get_settings().JWT_REFRESH_TOKEN_EXPIRE_DAYS)
    except Exception:
        days = 7
    return max(days, 1) * 24 * 60 * 60


def set_refresh_cookie(
    response: Response, refresh_token: str, request: Optional[Request] = None
) -> None:
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        max_age=_refresh_max_age_seconds(),
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        secure=cookie_secure(request),
        samesite=cookie_samesite(),
    )


def clear_refresh_cookie(response: Response, request: Optional[Request] = None) -> None:
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        secure=cookie_secure(request),
        samesite=cookie_samesite(),
    )


def get_refresh_cookie(request: Request) -> Optional[str]:
    value = request.cookies.get(REFRESH_COOKIE_NAME)
    return value or None


def has_csrf_header(request: Request) -> bool:
    return (
        request.headers.get(CSRF_HEADER_NAME, "").strip().lower() == CSRF_HEADER_VALUE
    )

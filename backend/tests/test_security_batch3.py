"""Regression tests for security batch 3: B-04, B-03.

- B-04: requirement tag filtering binds tag values as parameters
  (multi-tag AND semantics unchanged); a quote / injection payload
  tag returns an empty result instead of a SQL error or extra rows.
  SQLite has no JSON_CONTAINS, so the test registers a faithful
  stand-in function; the bound-parameter path under test is the
  production one.
- B-03: user-supplied outbound URLs (webhook delivery, performance
  probe, security scan) are validated by src.utils.url_guard:
  http/https only, no embedded credentials, and every resolved
  address must be globally routable. Redirect hops are re-validated.
  DNS is mocked; no real external network is touched.
"""

import asyncio
import json
import socket
import uuid

import pytest
from sqlalchemy import event, insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.utils.url_guard import UnsafeUrlError, validate_public_url


# ---------------------------------------------------------------- B-04


def _json_contains(doc, candidate):
    try:
        parsed_doc = json.loads(doc) if isinstance(doc, str) else doc
        parsed_candidate = (
            json.loads(candidate) if isinstance(candidate, str) else candidate
        )
    except (TypeError, ValueError):
        return 0
    if isinstance(parsed_doc, list):
        return 1 if parsed_candidate in parsed_doc else 0
    return 1 if parsed_doc == parsed_candidate else 0


async def _search_by_tags(tmp_path, tags):
    from src.models.requirement import Requirement, RequirementType
    from src.repositories.requirement_repository import RequirementRepository

    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path}/req-{uuid.uuid4().hex}.db"
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _register(dbapi_connection, _record):
        dbapi_connection.create_function("JSON_CONTAINS", 2, _json_contains)

    async with engine.begin() as conn:
        await conn.run_sync(
            lambda sync_conn: Requirement.__table__.create(sync_conn)
        )
        await conn.execute(
            insert(Requirement.__table__),
            [
                {
                    "id": 1,
                    "requirement_code": "REQ-1",
                    "project_id": 1,
                    "title": "one",
                    "requirement_type": RequirementType.FUNCTIONAL,
                    "creator_id": 1,
                    "tags": ["alpha", "beta"],
                },
                {
                    "id": 2,
                    "requirement_code": "REQ-2",
                    "project_id": 1,
                    "title": "two",
                    "requirement_type": RequirementType.FUNCTIONAL,
                    "creator_id": 1,
                    "tags": ["alpha"],
                },
                {
                    "id": 3,
                    "requirement_code": "REQ-3",
                    "project_id": 1,
                    "title": "three",
                    "requirement_type": RequirementType.FUNCTIONAL,
                    "creator_id": 1,
                    "tags": ["o'clock"],
                },
            ],
        )

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        repo = RequirementRepository(session)
        rows, total = await repo.search_requirements({"tags": tags})
        codes = sorted(row.requirement_code for row in rows)
    await engine.dispose()
    return codes, total


def test_tag_filter_normal_and_multi_tag_and(tmp_path):
    codes, total = asyncio.run(_search_by_tags(tmp_path, ["alpha"]))
    assert codes == ["REQ-1", "REQ-2"] and total == 2
    # multi-tag keeps the original AND semantics
    codes, total = asyncio.run(_search_by_tags(tmp_path, ["alpha", "beta"]))
    assert codes == ["REQ-1"] and total == 1


def test_tag_filter_quote_and_injection_payload(tmp_path):
    # a stored tag containing a quote is found literally...
    codes, _ = asyncio.run(_search_by_tags(tmp_path, ["o'clock"]))
    assert codes == ["REQ-3"]
    # ...while quote / injection payloads match nothing (no 500, no leak)
    for payload in ["'", "' OR '1'='1", 'x") OR 1=1 --', "alpha' OR 'x'='x"]:
        codes, total = asyncio.run(_search_by_tags(tmp_path, [payload]))
        assert codes == [] and total == 0, payload


# ---------------------------------------------------------------- B-03


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:18099/hook",
        "http://127.1/hook",
        "http://localhost:8000/health",
        "http://foo.localhost/hook",
        "http://10.0.0.5/hook",
        "http://172.16.3.4/hook",
        "http://192.168.1.10/hook",
        "http://169.254.169.254/latest/meta-data/",
        "http://0.0.0.0/hook",
        "http://[::1]/hook",
        "http://[fe80::1]/hook",
        "http://[::ffff:127.0.0.1]/hook",
        "http://100.64.0.1/hook",
        "file:///etc/passwd",
        "ftp://8.8.8.8/file",
        "gopher://8.8.8.8/",
        "http://user:pass@8.8.8.8/hook",
        "https://user@8.8.8.8/hook",
        "http:///no-host",
        "not-a-url",
    ],
)
def test_url_guard_rejects_unsafe_urls(url, monkeypatch):
    monkeypatch.delenv("ALLOW_PRIVATE_WEBHOOK_URLS", raising=False)
    with pytest.raises(UnsafeUrlError):
        validate_public_url(url)


def _fake_resolver(mapping):
    def resolve(host, port, proto=0):
        ips = mapping[host]
        return [
            (
                socket.AF_INET6 if ":" in ip else socket.AF_INET,
                socket.SOCK_STREAM,
                proto,
                "",
                (ip, port),
            )
            for ip in ips
        ]

    return resolve


def test_url_guard_allows_public_and_rejects_private_dns(monkeypatch):
    monkeypatch.delenv("ALLOW_PRIVATE_WEBHOOK_URLS", raising=False)
    # public IP literal, no DNS needed
    assert validate_public_url("https://8.8.8.8/hook") == "https://8.8.8.8/hook"
    # hostname resolving to a public address (mocked DNS)
    public = _fake_resolver({"hooks.example.com": ["93.184.216.34"]})
    assert validate_public_url("https://hooks.example.com/x", resolver=public)
    # hostname resolving into the internal network (DNS rebinding shape)
    private = _fake_resolver({"evil.example.com": ["127.0.0.1"]})
    with pytest.raises(UnsafeUrlError):
        validate_public_url("http://evil.example.com/x", resolver=private)
    # mixed answers: any non-global address rejects the whole URL
    mixed = _fake_resolver({"mixed.example.com": ["93.184.216.34", "10.0.0.1"]})
    with pytest.raises(UnsafeUrlError):
        validate_public_url("http://mixed.example.com/x", resolver=mixed)


def test_url_guard_private_opt_in_switch(monkeypatch):
    monkeypatch.setenv("ALLOW_PRIVATE_WEBHOOK_URLS", "true")
    assert validate_public_url("http://127.0.0.1:18099/hook")
    # scheme / embedded-credential checks still apply when opted in
    with pytest.raises(UnsafeUrlError):
        validate_public_url("file:///etc/passwd")
    with pytest.raises(UnsafeUrlError):
        validate_public_url("http://user:pass@127.0.0.1/hook")


class _FakeResponse:
    def __init__(self, status, headers=None):
        self.status = status
        self.headers = headers or {}

    async def text(self):
        return ""

    async def read(self):
        return b""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None


def _install_fake_session(monkeypatch, responses, calls):
    import src.services.webhook_service as webhook_module

    class FakeSession:
        def __init__(self, timeout=None, connector=None):
            calls.append({"connector": connector})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        def request(self, method, url, data=None, headers=None,
                    allow_redirects=True):
            calls.append(
                {"method": method, "url": url,
                 "allow_redirects": allow_redirects}
            )
            return responses.pop(0)

    monkeypatch.setattr(webhook_module.aiohttp, "ClientSession", FakeSession)
    return webhook_module


def test_webhook_send_rejects_private_without_connecting(monkeypatch):
    monkeypatch.delenv("ALLOW_PRIVATE_WEBHOOK_URLS", raising=False)
    calls = []
    webhook_module = _install_fake_session(monkeypatch, [], calls)
    service = webhook_module.WebhookService(
        webhook_module.WebhookConfig(max_retries=0, retry_delay=0)
    )
    ok = asyncio.run(
        service.send_webhook("http://127.0.0.1:18099/sectest", {"a": 1})
    )
    assert ok is False
    assert calls == []  # validation happens before any connection


def test_webhook_send_public_url_uses_pinned_no_redirect(monkeypatch):
    monkeypatch.delenv("ALLOW_PRIVATE_WEBHOOK_URLS", raising=False)
    monkeypatch.setattr(
        socket, "getaddrinfo",
        _fake_resolver({"hooks.example.com": ["93.184.216.34"]}),
    )
    calls = []
    webhook_module = _install_fake_session(
        monkeypatch, [_FakeResponse(200)], calls
    )
    service = webhook_module.WebhookService(
        webhook_module.WebhookConfig(max_retries=0, retry_delay=0)
    )
    ok = asyncio.run(
        service.send_webhook("https://hooks.example.com/x", {"a": 1})
    )
    assert ok is True
    request_call = [c for c in calls if "url" in c][0]
    assert request_call["allow_redirects"] is False
    # a pinned connector (validated-IP resolver) was supplied
    assert [c for c in calls if "connector" in c][0]["connector"] is not None


def test_webhook_redirect_into_private_is_blocked(monkeypatch):
    monkeypatch.delenv("ALLOW_PRIVATE_WEBHOOK_URLS", raising=False)
    monkeypatch.setattr(
        socket, "getaddrinfo",
        _fake_resolver({"hooks.example.com": ["93.184.216.34"]}),
    )
    calls = []
    webhook_module = _install_fake_session(
        monkeypatch,
        [_FakeResponse(302, {"Location": "http://127.0.0.1:8000/admin"})],
        calls,
    )
    service = webhook_module.WebhookService(
        webhook_module.WebhookConfig(max_retries=0, retry_delay=0)
    )
    ok = asyncio.run(
        service.send_webhook("https://hooks.example.com/x", {"a": 1})
    )
    assert ok is False
    # only the first (public) hop was requested
    assert len([c for c in calls if "url" in c]) == 1


def test_performance_probe_and_security_scan_reject_private(monkeypatch):
    monkeypatch.delenv("ALLOW_PRIVATE_WEBHOOK_URLS", raising=False)
    from src.api.v1.performance_tests import _probe_url
    from src.api.v1.security_tests import _scan_target

    probe = _probe_url("http://127.0.0.1:9/internal")
    assert probe["success"] is False
    assert "非公网" in (probe["error"] or "")

    scan = _scan_target("http://169.254.169.254/latest/meta-data/", [])
    assert scan["status_code"] is None
    assert "非公网" in (scan["error"] or "")

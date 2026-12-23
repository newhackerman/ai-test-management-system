"""SSRF guard for user-supplied outbound URLs (B-03).

Every chain that makes the backend request a user-controlled URL
(webhook delivery / test-webhook, performance-test probe, security-test
scan) must go through this module:

- only ``http``/``https`` schemes, no embedded credentials
  (``http://user:pass@host/``), a real hostname is required;
- the hostname is resolved and *every* resulting address must be a
  globally routable unicast address. Loopback, private (RFC 1918),
  link-local (incl. the cloud metadata address 169.254.169.254),
  CGNAT, multicast, reserved, documentation and unspecified
  (0.0.0.0 / ::) addresses are rejected, for IPv4 and IPv6 alike
  (IPv4-mapped IPv6 is unwrapped before the check). ``localhost``
  names are rejected without relying on resolver behaviour;
- connections are pinned to the validated addresses (see
  :func:`open_public_url` and :func:`pinned_aiohttp_connector`), so a
  DNS answer that changes between validation and connect (DNS
  rebinding / TOCTOU) cannot redirect the request to an internal
  address. TLS SNI and certificate verification still use the
  original hostname;
- redirects are followed manually (bounded) and each hop is
  re-validated and re-pinned, so a public URL cannot 302 into the
  internal network.

Local development / legitimate intranet webhooks: set
``ALLOW_PRIVATE_WEBHOOK_URLS=true`` to allow non-global targets.
It defaults to off and must stay off in production; scheme and
embedded-credential checks still apply when it is on.
"""

import http.client
import ipaddress
import os
import socket
import ssl
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

__all__ = [
    "UnsafeUrlError",
    "allow_private_urls",
    "validate_public_url",
    "resolve_public_url",
    "open_public_url",
    "pinned_aiohttp_connector",
]

_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_TRUTHY = {"1", "true", "yes", "on"}


class UnsafeUrlError(ValueError):
    """Raised when a user-supplied URL must not be requested."""


def allow_private_urls() -> bool:
    """Explicit opt-in for local-dev / intranet targets (default off)."""
    return os.getenv("ALLOW_PRIVATE_WEBHOOK_URLS", "").strip().lower() in _TRUTHY


def _is_global(ip: ipaddress._BaseAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    # is_global is False for loopback/private/link-local/CGNAT/
    # multicast/reserved/documentation/unspecified. Note: a few
    # special-purpose ranges Python marks global=False are rejected
    # too, which is the safe direction for an SSRF guard.
    return bool(ip.is_global)


def _parse(url: str):
    if not isinstance(url, str) or not url.strip():
        raise UnsafeUrlError("URL 不能为空")
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in ("http", "https"):
        raise UnsafeUrlError(f"不允许的 URL scheme: {parsed.scheme or '(空)'}")
    if parsed.username or parsed.password:
        raise UnsafeUrlError("URL 不允许内嵌凭据")
    host = parsed.hostname
    if not host:
        raise UnsafeUrlError("URL 缺少主机名")
    try:
        port = parsed.port
    except ValueError:
        raise UnsafeUrlError("URL 端口不合法")
    return parsed, host.rstrip(".").lower(), port


def resolve_public_url(
    url: str,
    *,
    resolver: Optional[Callable] = None,
    allow_private: Optional[bool] = None,
) -> Tuple[str, List[str]]:
    """Validate ``url`` and return ``(url, [validated IP, ...])``.

    The returned addresses are the only ones a caller may connect to
    for this URL (pinning); re-resolving the hostname at connect time
    would reopen the DNS-rebinding window.
    """
    parsed, host, port = _parse(url)
    if allow_private is None:
        allow_private = allow_private_urls()

    if not allow_private and (host == "localhost" or host.endswith(".localhost")):
        raise UnsafeUrlError("不允许请求 localhost")

    # IP literal (incl. IPv6): no DNS involved.
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if not allow_private and not _is_global(literal):
            raise UnsafeUrlError(f"不允许请求非公网地址: {host}")
        return url.strip(), [str(literal)]

    resolve = resolver or socket.getaddrinfo
    effective_port = port or (443 if parsed.scheme.lower() == "https" else 80)
    try:
        infos = resolve(host, effective_port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, ValueError) as exc:
        raise UnsafeUrlError(f"主机名无法解析: {host}") from exc

    ips: List[str] = []
    for info in infos or []:
        sockaddr = info[4]
        ip_text = str(sockaddr[0])
        if ip_text not in ips:
            ips.append(ip_text)
    if not ips:
        raise UnsafeUrlError(f"主机名无法解析: {host}")

    if not allow_private:
        for ip_text in ips:
            # getaddrinfo also normalises inet_aton forms such as
            # 2130706433 / 0177.0.0.1 to 127.0.0.1, so they are
            # caught here even though they are not IP literals.
            if not _is_global(ipaddress.ip_address(ip_text)):
                raise UnsafeUrlError(f"主机名 {host} 解析到非公网地址，已拒绝请求")
    return url.strip(), ips


def validate_public_url(url: str, **kwargs) -> str:
    """Validate ``url`` (see module docstring); return it unchanged."""
    validated, _ips = resolve_public_url(url, **kwargs)
    return validated


# --- pinned synchronous HTTP (performance probe / security scan) ---


class _PinnedHTTPConnection(http.client.HTTPConnection):
    pinned_ip: str = ""

    def connect(self):  # noqa: D102 - dial the validated IP only
        self.sock = socket.create_connection(
            (self.pinned_ip, self.port), self.timeout, self.source_address
        )


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    pinned_ip: str = ""

    def connect(self):  # noqa: D102 - dial IP, verify cert for hostname
        raw = socket.create_connection(
            (self.pinned_ip, self.port), self.timeout, self.source_address
        )
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


class _PinnedResponse:
    """Context manager wrapping an http.client response + connection."""

    def __init__(self, response, connection):
        self._response = response
        self._connection = connection
        self.status = response.status
        self.headers = response.headers

    def read(self, amt: Optional[int] = None) -> bytes:
        return self._response.read(amt)

    def close(self) -> None:
        try:
            self._response.close()
        finally:
            self._connection.close()

    def __enter__(self) -> "_PinnedResponse":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def open_public_url(
    url: str,
    *,
    timeout: float = 5,
    headers: Optional[Dict[str, str]] = None,
    max_redirects: int = 5,
) -> _PinnedResponse:
    """GET ``url`` after SSRF validation, pinned to validated IPs.

    Redirects are followed manually; every hop is re-validated and
    re-pinned. Raises :class:`UnsafeUrlError` for blocked targets.
    """
    current = url
    for _hop in range(max_redirects + 1):
        validated, ips = resolve_public_url(current)
        parsed, host, port = _parse(validated)
        is_https = parsed.scheme.lower() == "https"
        effective_port = port or (443 if is_https else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        request_headers = {"Accept-Encoding": "identity", "Connection": "close"}
        if headers:
            request_headers.update(headers)
        # Host header must name the original host, not the pinned IP.
        host_header = f"[{host}]" if ":" in host else host
        if port:
            host_header = f"{host_header}:{port}"
        request_headers["Host"] = host_header

        last_error: Optional[Exception] = None
        response = None
        connection = None
        for ip in ips:
            if is_https:
                connection = _PinnedHTTPSConnection(
                    host,
                    effective_port,
                    timeout=timeout,
                    context=ssl.create_default_context(),
                )
            else:
                connection = _PinnedHTTPConnection(
                    host, effective_port, timeout=timeout
                )
            connection.pinned_ip = ip
            try:
                connection.request("GET", path, headers=request_headers)
                response = connection.getresponse()
                break
            except Exception as exc:  # try the next validated address
                last_error = exc
                connection.close()
                connection = None
        if response is None:
            raise last_error or UnsafeUrlError(f"无法连接: {host}")

        location = response.headers.get("Location")
        if response.status in _REDIRECT_STATUSES and location:
            response.read()
            response.close()
            connection.close()
            current = urljoin(validated, location)
            continue
        return _PinnedResponse(response, connection)
    raise UnsafeUrlError("重定向次数过多")


# --- pinned aiohttp connector (webhook delivery) ---


def pinned_aiohttp_connector(url: str, ips: List[str]):
    """Return an aiohttp TCPConnector that only dials ``ips`` for url's host.

    aiohttp still uses the original hostname for the Host header and
    TLS SNI/certificate verification; only DNS resolution is pinned
    to the addresses validated by :func:`resolve_public_url`.
    """
    import aiohttp
    from aiohttp.abc import AbstractResolver

    _parsed, host, _port = _parse(url)

    class _PinnedResolver(AbstractResolver):
        async def resolve(self, hostname, port=0, family=socket.AF_INET):
            if hostname.rstrip(".").lower() != host:
                raise UnsafeUrlError(f"拒绝解析未校验主机: {hostname}")
            entries = []
            for ip in ips:
                ip_obj = ipaddress.ip_address(ip)
                entries.append(
                    {
                        "hostname": hostname,
                        "host": ip,
                        "port": port,
                        "family": (
                            socket.AF_INET6
                            if isinstance(ip_obj, ipaddress.IPv6Address)
                            else socket.AF_INET
                        ),
                        "proto": 0,
                        "flags": socket.AI_NUMERICHOST,
                    }
                )
            return entries

        async def close(self):
            return None

    return aiohttp.TCPConnector(resolver=_PinnedResolver(), family=socket.AF_UNSPEC)

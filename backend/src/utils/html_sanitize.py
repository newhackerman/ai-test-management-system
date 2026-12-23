"""Server-side sanitisation for rich-text fields (B-06 stored XSS).

Rich-text inputs (project / requirement descriptions, acceptance
criteria) are rendered as HTML by the frontend preview, so the stored
value must never carry scriptable markup.  The frontend additionally
runs DOMPurify before ``dangerouslySetInnerHTML``; this module is the
server-side half of the defence in depth, so a payload stored through
the API is already inert when it is read back.

``bleach`` is the primary engine (it is declared in
``backend/requirements.txt``).  A stdlib whitelist fallback keeps the
protection working in environments where bleach is not installed
instead of silently storing raw HTML.
"""

from __future__ import annotations

import html
from html.parser import HTMLParser
from typing import Optional
from urllib.parse import urlparse

try:  # pragma: no cover - exercised when bleach is installed
    import bleach
except ImportError:  # pragma: no cover - fallback path
    bleach = None

ALLOWED_TAGS = [
    "a",
    "abbr",
    "b",
    "blockquote",
    "br",
    "code",
    "div",
    "em",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "i",
    "li",
    "ol",
    "p",
    "pre",
    "s",
    "span",
    "strong",
    "table",
    "tbody",
    "td",
    "th",
    "thead",
    "tr",
    "u",
    "ul",
]

ALLOWED_ATTRIBUTES = {
    "a": ["href", "title"],
    "abbr": ["title"],
    "td": ["colspan", "rowspan"],
    "th": ["colspan", "rowspan"],
}

ALLOWED_PROTOCOLS = ["http", "https", "mailto"]

# Tags whose *contents* are dropped entirely by the fallback parser
# (bleach strips the tag but keeps inert text; both are safe, the
# fallback is simply stricter).
_DROP_CONTENT_TAGS = {
    "script",
    "style",
    "iframe",
    "object",
    "embed",
    "form",
    "svg",
    "math",
}
_VOID_TAGS = {"br"}


def _href_is_safe(href: str) -> bool:
    href = href.strip()
    if not href:
        return False
    # Relative URLs and fragments carry no scheme and are safe.
    if href.startswith(("/", "#", "?", "./", "../")):
        return True
    scheme = urlparse(href).scheme.lower()
    return scheme in ALLOWED_PROTOCOLS


class _WhitelistSanitizer(HTMLParser):
    """Stdlib fallback: re-emit only whitelisted tags/attributes."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._drop_depth = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _DROP_CONTENT_TAGS:
            self._drop_depth += 1
            return
        if self._drop_depth or tag not in ALLOWED_TAGS:
            return
        rendered_attrs = ""
        for name, value in attrs:
            name = name.lower()
            if name not in ALLOWED_ATTRIBUTES.get(tag, []):
                continue
            value = value or ""
            if name == "href" and not _href_is_safe(value):
                continue
            rendered_attrs += f' {name}="{html.escape(value, quote=True)}"'
        if tag == "a":
            rendered_attrs += ' rel="noopener noreferrer"'
        self._parts.append(f"<{tag}{rendered_attrs}>")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag.lower() in ALLOWED_TAGS and tag.lower() not in _VOID_TAGS:
            self._parts.append(f"</{tag.lower()}>")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _DROP_CONTENT_TAGS:
            if self._drop_depth:
                self._drop_depth -= 1
            return
        if self._drop_depth or tag not in ALLOWED_TAGS or tag in _VOID_TAGS:
            return
        self._parts.append(f"</{tag}>")

    def handle_data(self, data):
        if not self._drop_depth:
            self._parts.append(html.escape(data))

    def handle_comment(self, data):  # comments are never emitted
        return

    def result(self) -> str:
        return "".join(self._parts)


def _sanitize_fallback(value: str) -> str:
    parser = _WhitelistSanitizer()
    parser.feed(value)
    parser.close()
    return parser.result()


def sanitize_rich_text(value: Optional[str]) -> Optional[str]:
    """Return ``value`` with all scriptable markup removed.

    ``None`` passes through so optional fields keep their semantics.
    Plain text without markup is returned unchanged apart from HTML
    entity escaping of ``<``/``>``/``&`` that are not part of an
    allowed tag, which renders identically as text.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        value = str(value)
    if bleach is not None:
        return bleach.clean(
            value,
            tags=ALLOWED_TAGS,
            attributes=ALLOWED_ATTRIBUTES,
            protocols=ALLOWED_PROTOCOLS,
            strip=True,
            strip_comments=True,
        )
    return _sanitize_fallback(value)

"""Private helpers shared by the tools and document loaders."""

from __future__ import annotations

import ipaddress
import re
import socket
from typing import Any
from urllib.parse import urlsplit

from diffbot.errors import APIError

BUILTIN_EXTRACT_APIS: tuple[str, ...] = (
    "analyze",
    "article",
    "product",
    "discussion",
    "image",
    "video",
    "list",
    "event",
    "job",
)
"""The Diffbot extract APIs an agent may pick without developer opt-in."""

# Other Diffbot endpoints under `/v3` and `/v4`. They match the name pattern but
# are not extract APIs (`crawl` and `bulk` can create and delete jobs).
_RESERVED_APIS = frozenset({"crawl", "bulk", "account"})
_API_NAME = re.compile(r"[A-Za-z0-9_-]+")
_RESERVED_EXTRACT_OPTIONS = frozenset({"url", "api", "fmt"})
_URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_BRACKETED_NETLOC = re.compile(r"\[[^\[\]]*\](:[0-9]*)?")
_HOST_CHARS = re.compile(r"[a-z0-9._-]+")
_NUMERIC_LABEL = re.compile(r"[0-9]+|0x[0-9a-f]*")
_INTERNAL_SUFFIXES = (
    ".localhost",
    ".localdomain",
    ".local",
    ".internal",
    ".home.arpa",
)
# Cloud metadata services on addresses `ipaddress` may treat as public.
_METADATA_ADDRESSES = frozenset(
    ipaddress.ip_address(a) for a in ("168.63.129.16", "192.0.0.192")
)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")

_TOKEN_PARAM = re.compile(r"(token(?:=|%3D))[^&#\s\"'<>,}\]]+", re.IGNORECASE)
# Real tokens are far longer; replacing a very short string would mangle messages.
_MIN_LITERAL_TOKEN = 8
_MAX_ERROR_DETAIL = 200

# Statuses that signal an infrastructure problem rather than a bad request.
_INFRA_STATUSES = frozenset({401, 403, 429})


def check_api_name(name: str) -> str:
    """Return `name` if it is safe to use as an extract API path segment."""
    if not _API_NAME.fullmatch(name) or name.lower() in _RESERVED_APIS:
        msg = f"{name!r} is not an allowed Diffbot extract API name."
        raise ValueError(msg)
    return name


def check_extract_options(options: dict[str, Any]) -> dict[str, Any]:
    """Reject keys that the component already passes to `extract` itself."""
    reserved = sorted(_RESERVED_EXTRACT_OPTIONS & set(options))
    if reserved:
        msg = (
            f"extract_options may not set {', '.join(reserved)}: "
            "use the component's own argument instead."
        )
        raise ValueError(msg)
    return options


def _is_public_address(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    if isinstance(address, ipaddress.IPv6Address):
        # Judge an address that wraps an IPv4 one by the IPv4 it reaches.
        embedded = address.ipv4_mapped or address.sixtofour
        if address in _NAT64:
            embedded = ipaddress.IPv4Address(address.packed[-4:])
        if embedded is not None:
            return _is_public_address(embedded)
        if address.is_site_local:
            return False
    return (
        address.is_global
        and not address.is_multicast
        and not address.is_reserved
        and address not in _METADATA_ADDRESSES
    )


def _is_public_host(host: str) -> bool:
    """Whether `host` is a public name or IP address. Does not resolve DNS."""
    if ":" in host:
        try:
            return _is_public_address(ipaddress.IPv6Address(host))
        except ValueError:
            return False
    try:
        # IDNA folds fullwidth digits, ideographic dots and soft hyphens, which
        # a fetcher would fold too.
        name = host.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError:
        return False
    if not _HOST_CHARS.fullmatch(name):
        return False
    if _NUMERIC_LABEL.fullmatch(name.rsplit(".", 1)[-1]):
        # `inet_aton` reads every IPv4 spelling: `127.1`, `2130706433`,
        # `0x7f000001`, `0177.0.0.1`.
        try:
            packed = socket.inet_aton(name)
        except OSError:
            return False
        return _is_public_address(ipaddress.IPv4Address(packed))
    # A name without a dot (`localhost`, `metadata`) is never a public site.
    return "." in name and not name.endswith(_INTERNAL_SUFFIXES)


def normalize_web_url(url: str) -> str | None:
    """Return an http(s) form of `url`, or None if it isn't a public web address.

    A bare domain gets `https://`. URLs with another scheme, without a host, with
    embedded credentials, or pointing at a private, loopback, link-local,
    reserved or cloud-metadata host are refused.
    """
    url = url.strip()
    # `urlsplit` silently drops some control characters, so what was checked
    # would differ from what is sent.
    if not url or _CONTROL_CHARS.search(url):
        return None
    if not _URL_SCHEME.match(url):
        url = f"https://{url}"
    try:
        parts = urlsplit(url)
        _ = parts.port  # Raises on a non-numeric port.
    except ValueError:
        return None
    host = parts.hostname
    netloc = parts.netloc
    if (
        parts.scheme not in ("http", "https")
        or not host
        # Parsers disagree about these, so the host they reach is ambiguous.
        or any(c in netloc for c in "@%\\")
        or netloc.endswith(":")
        or (
            ("[" in netloc or "]" in netloc) and not _BRACKETED_NETLOC.fullmatch(netloc)
        )
        or not _is_public_host(host)
    ):
        return None
    # Lowercase the scheme: the SDK's own prefix check is case-sensitive.
    return parts.scheme + url[url.index(":") :]


def redact_url(url: str) -> str:
    """Drop credentials, query string and fragment from `url` for logging."""
    base = re.split(r"[?#]", url, maxsplit=1)[0]
    return re.sub(r"^([A-Za-z][A-Za-z0-9+.-]*://)?[^/]*@", r"\1", base)


def extract_body(raw: dict[str, Any]) -> str:
    """Return the page body from an extract response.

    Markdown (`mode=llm`) responses carry it in `objects[0].content`; plain
    responses use `text`.
    """
    objects = raw.get("objects") or []
    first = objects[0] if objects else {}
    return (
        first.get("content")
        or first.get("text")
        or first.get("markdown")
        or raw.get("markdown")
        or ""
    )


def is_infra_error(exc: APIError) -> bool:
    """Whether `exc` should propagate instead of being handed back to the model.

    Only 4xx responses other than auth and rate limiting are something a
    different request could fix.
    """
    return exc.status_code in _INFRA_STATUSES or not 400 <= exc.status_code < 500


def scrub_token(text: str, token: str | None) -> str:
    """Remove `token`, and any `token=` value, from text bound for the model."""
    if token and len(token) >= _MIN_LITERAL_TOKEN:
        text = text.replace(token, "REDACTED")
    return _TOKEN_PARAM.sub(r"\1REDACTED", text)


def api_error_result(exc: APIError, token: str | None) -> dict[str, Any]:
    """The error dict a tool returns for a recoverable `APIError`."""
    # Not `str(exc)`: it truncates the body first, which can leave part of a
    # token that no longer matches.
    detail = scrub_token(exc.message or exc.body, token)
    if len(detail) > _MAX_ERROR_DETAIL:
        detail = f"{detail[:_MAX_ERROR_DETAIL]}..."
    return {
        "error": f"Diffbot API error {exc.status_code}: {detail}",
        "statusCode": exc.status_code,
    }


def truncate(text: str, limit: int | None) -> str:
    """Cap `text` at `limit` characters, appending a visible marker."""
    if limit is None or len(text) <= limit:
        return text
    return f"{text[:limit]}... [truncated {len(text) - limit} characters]"

"""Private helpers shared by the tools and document loaders."""

from __future__ import annotations

import re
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


def normalize_web_url(url: str) -> str | None:
    """Return an http(s) form of `url`, or None if it isn't a usable web address.

    A bare domain gets `https://`. URLs with another scheme, without a host, or
    with embedded credentials are refused.
    """
    url = url.strip()
    if not url:
        return None
    if not _URL_SCHEME.match(url):
        url = f"https://{url}"
    try:
        parts = urlsplit(url)
        _ = parts.port  # Raises on a non-numeric port.
    except ValueError:
        return None
    host = parts.hostname
    if (
        parts.scheme not in ("http", "https")
        or not host
        or any(c.isspace() for c in host)
        or "@" in parts.netloc
        or parts.netloc.endswith(":")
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


def api_error_result(exc: APIError) -> dict[str, Any]:
    """The error dict a tool returns for a recoverable `APIError`."""
    return {"error": str(exc), "statusCode": exc.status_code}


def truncate(text: str, limit: int | None) -> str:
    """Cap `text` at `limit` characters, appending a visible marker."""
    if limit is None or len(text) <= limit:
        return text
    return f"{text[:limit]}... [truncated {len(text) - limit} characters]"

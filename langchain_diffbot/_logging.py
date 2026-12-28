"""Redact the Diffbot API token from `httpx` request logs.

Extract, DQL, crawl and NLP send the token as a `token` query parameter, and
`httpx` logs the full request URL.
"""

from __future__ import annotations

import logging
import re
from typing import Any

_TOKEN_QUERY = re.compile(r"([?&]token=)[^&#\s\"']+")


def _redact(value: Any) -> Any:
    """Return `value` with token values redacted, unchanged if it holds none."""
    try:
        text = str(value)
    except Exception:  # Never break logging.
        return value
    redacted = _TOKEN_QUERY.sub(r"\1REDACTED", text)
    return value if redacted == text else redacted


class _TokenRedactingFilter(logging.Filter):
    """Rewrite `token=<value>` query parameters to `token=REDACTED`."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            # `logging` prints `msg` and `args` when formatting fails.
            record.msg = _redact(record.msg)
            if isinstance(record.args, dict):
                record.args = {k: _redact(v) for k, v in record.args.items()}
            elif record.args:
                record.args = tuple(_redact(a) for a in record.args)
            return True
        redacted = _redact(message)
        if redacted != message:
            # The token may have come from an argument (e.g. an `httpx.URL`), so
            # store the formatted text and drop the arguments.
            record.msg = redacted
            record.args = None
        return True


def install_httpx_token_filter() -> None:
    """Attach the redacting filter to the `httpx` logger, at most once."""
    logger = logging.getLogger("httpx")
    if not any(isinstance(f, _TokenRedactingFilter) for f in logger.filters):
        logger.addFilter(_TokenRedactingFilter())

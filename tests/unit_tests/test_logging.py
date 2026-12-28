"""The Diffbot token is redacted from `httpx` logs (no network)."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest
from diffbot import Diffbot, DiffbotAsync

from langchain_diffbot import DiffbotKnowledgeGraphTool
from langchain_diffbot._logging import (
    _TokenRedactingFilter,
    install_httpx_token_filter,
)

SECRET = "s3cr3t-token"
URL = f"https://kg.diffbot.com/kg/v3/dql?token={SECRET}&size=1"
REDACTED_URL = "https://kg.diffbot.com/kg/v3/dql?token=REDACTED&size=1"


def _installed() -> int:
    filters = logging.getLogger("httpx").filters
    return sum(isinstance(f, _TokenRedactingFilter) for f in filters)


async def test_httpx_info_logs_are_redacted_not_muted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"data": []}))
    tool = DiffbotKnowledgeGraphTool(
        client=Diffbot(token=SECRET, transport=transport),
        async_client=DiffbotAsync(token=SECRET, transport=transport),
    )
    with caplog.at_level(logging.INFO, logger="httpx"):
        tool.invoke({"query": "q"})
        await tool.ainvoke({"query": "q"})

    messages = [r.getMessage() for r in caplog.records if r.name == "httpx"]
    assert len(messages) == 2
    assert all("HTTP Request: POST" in m for m in messages)
    assert all("token=REDACTED" in m for m in messages)
    assert SECRET not in caplog.text


@pytest.mark.parametrize(
    ("msg", "args", "expected"),
    [
        (f"GET {URL}", (), f"GET {REDACTED_URL}"),
        ("GET %s %d", (URL, 200), f"GET {REDACTED_URL} 200"),
        ("GET %s", (httpx.URL(URL),), f"GET {REDACTED_URL}"),
        ("GET %r", (httpx.URL(URL),), f"GET URL('{REDACTED_URL}')"),
        ("GET %(url)s", ({"url": httpx.URL(URL)},), f"GET {REDACTED_URL}"),
        (httpx.URL(URL), (), REDACTED_URL),
        ("GET ?token=%s", (SECRET,), "GET ?token=REDACTED"),
        ("GET %s %d", ("https://e.com/a", 200), "GET https://e.com/a 200"),
    ],
    ids=["msg", "tuple", "url", "repr", "dict", "url-msg", "split", "no-token"],
)
def test_record_shapes(
    msg: Any, args: tuple, expected: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger="httpx"):
        logging.getLogger("httpx").debug(msg, *args)
    [record] = caplog.records
    assert record.getMessage() == expected


@pytest.mark.parametrize(
    "args",
    [(httpx.URL(URL), "not-a-number"), ({"url": URL},)],
    ids=["tuple", "dict"],
)
def test_unformattable_record_is_still_redacted(args: tuple) -> None:
    record = logging.getLogger("httpx").makeRecord(
        "httpx", logging.INFO, __file__, 1, f"{URL} %s %d", args, None
    )
    assert _TokenRedactingFilter().filter(record)
    assert SECRET not in f"{record.msg} {record.args}"


def test_filter_is_installed_once() -> None:
    for _ in range(3):
        DiffbotKnowledgeGraphTool(client=Diffbot(token="t"))
        install_httpx_token_filter()
    assert _installed() == 1

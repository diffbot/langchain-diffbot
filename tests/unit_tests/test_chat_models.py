"""Unit tests for `ChatDiffbot` (no network)."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from diffbot import Diffbot, DiffbotAsync
from diffbot.errors import DiffbotError
from langchain.messages import AIMessageChunk, HumanMessage, SystemMessage

from langchain_diffbot import ChatDiffbot

ASK_URL = "https://llm.diffbot.com/rag/v1/chat/completions"

SSE_BODY = (
    b'data: {"choices": [{"delta": {"content": "Hello"}}]}\n'
    b'data: {"choices": [{"delta": {"content": ", "}}]}\n'
    b'data: {"choices": [{"delta": {"content": "world"}}]}\n'
    b"data: [DONE]\n"
)


@respx.mock
def test_stream_yields_chunks() -> None:
    respx.post(ASK_URL).mock(return_value=httpx.Response(200, content=SSE_BODY))
    llm = ChatDiffbot(client=Diffbot(token="t"))
    chunks = list(llm.stream([HumanMessage(content="hi")]))
    contents = [c.content for c in chunks if isinstance(c, AIMessageChunk)]
    assert "".join(contents) == "Hello, world"


@respx.mock
def test_invoke_aggregates_stream() -> None:
    respx.post(ASK_URL).mock(return_value=httpx.Response(200, content=SSE_BODY))
    llm = ChatDiffbot(client=Diffbot(token="t"))
    result = llm.invoke([HumanMessage(content="hi")])
    assert result.content == "Hello, world"


@respx.mock
def test_message_role_mapping() -> None:
    route = respx.post(ASK_URL).mock(return_value=httpx.Response(200, content=SSE_BODY))
    llm = ChatDiffbot(client=Diffbot(token="t"))
    llm.invoke([SystemMessage(content="you are a bot"), HumanMessage(content="hi")])
    payload = json.loads(route.calls.last.request.content)
    roles = [m["role"] for m in payload["messages"]]
    assert roles == ["system", "user"]


@respx.mock
async def test_astream_yields_chunks() -> None:
    respx.post(ASK_URL).mock(return_value=httpx.Response(200, content=SSE_BODY))
    llm = ChatDiffbot(async_client=DiffbotAsync(token="t"))
    parts: list[str] = []
    async for chunk in llm.astream([HumanMessage(content="hi")]):
        if isinstance(chunk, AIMessageChunk) and isinstance(chunk.content, str):
            parts.append(chunk.content)
    assert "".join(parts) == "Hello, world"


@pytest.mark.parametrize(
    ("stop", "expected"),
    [
        (["world"], "Hello, "),
        (["lo, w"], "Hel"),  # Spans three chunks.
        (["Hello"], ""),
        (["zzz"], "Hello, world"),
        (["worlds"], "Hello, world"),  # A held-back partial match is flushed.
        ([""], "Hello, world"),
    ],
)
@respx.mock
async def test_stop_sequences(stop: list[str], expected: str) -> None:
    respx.post(ASK_URL).mock(return_value=httpx.Response(200, content=SSE_BODY))
    llm = ChatDiffbot(client=Diffbot(token="t"), async_client=DiffbotAsync(token="t"))
    assert llm.invoke("hi", stop=stop).content == expected
    assert (await llm.ainvoke("hi", stop=stop)).content == expected
    assert "".join(str(c.content) for c in llm.stream("hi", stop=stop)) == expected


@respx.mock
def test_list_content_is_sent_as_text() -> None:
    route = respx.post(ASK_URL).mock(return_value=httpx.Response(200, content=SSE_BODY))
    llm = ChatDiffbot(client=Diffbot(token="t"))
    content: list = [{"type": "text", "text": "hello "}, "there"]
    llm.invoke([HumanMessage(content=content)])
    payload = json.loads(route.calls.last.request.content)
    assert payload["messages"][0]["content"] == "hello there"


def test_non_text_content_is_rejected() -> None:
    llm = ChatDiffbot(client=Diffbot(token="t"))
    content: list = [{"type": "image_url", "image_url": {"url": "https://e.com"}}]
    with pytest.raises(ValueError, match="only accepts text"):
        llm.invoke([HumanMessage(content=content)])


@respx.mock
async def test_empty_stream_raises() -> None:
    respx.post(ASK_URL).mock(
        return_value=httpx.Response(200, content=b"data: [DONE]\n")
    )
    llm = ChatDiffbot(client=Diffbot(token="t"), async_client=DiffbotAsync(token="t"))
    with pytest.raises(DiffbotError, match="no answer"):
        llm.invoke("hi")
    with pytest.raises(DiffbotError, match="no answer"):
        await llm.ainvoke("hi")

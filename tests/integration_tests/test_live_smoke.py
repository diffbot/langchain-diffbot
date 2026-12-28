"""Live smoke test: one call per surface, 7 calls in a normal run.

Requires DIFFBOT_API_TOKEN. Skips locally without it; the integration workflow
fails instead. Assertions only check that results are non-empty, never exact
text, counts or order.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from diffbot import Diffbot, DiffbotAsync

from langchain_diffbot import (
    ChatDiffbot,
    DiffbotEntitiesTool,
    DiffbotExtractLoader,
    DiffbotExtractTool,
    DiffbotKnowledgeGraphRetriever,
    DiffbotKnowledgeGraphTool,
    DiffbotWebSearchRetriever,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("DIFFBOT_API_TOKEN"),
    reason="DIFFBOT_API_TOKEN not set",
)

PAGE_URL = "https://www.diffbot.com/products/extract/"
# The query the README quickstart uses.
INDUSTRY_QUERY = (
    'type:Organization categories.name:"Artificial Intelligence Software" '
    'location.city.name:"Boston"'
)


@pytest.fixture
def client() -> Iterator[Diffbot]:
    with Diffbot(token=os.environ["DIFFBOT_API_TOKEN"], timeout=60.0) as db:
        yield db


def _async_client() -> DiffbotAsync:
    return DiffbotAsync(token=os.environ["DIFFBOT_API_TOKEN"], timeout=60.0)


def test_extract_tool(client: Diffbot) -> None:
    out = DiffbotExtractTool(client=client).invoke({"url": PAGE_URL})
    assert "error" not in out
    assert out["content"].strip()
    assert out["title"]


async def test_extract_loader() -> None:
    async with _async_client() as db:
        loader = DiffbotExtractLoader(async_client=db, urls=[PAGE_URL])
        docs = [d async for d in loader.alazy_load()]
    assert len(docs) == 1
    assert docs[0].page_content.strip()


def test_knowledge_graph_retriever(client: Diffbot) -> None:
    retriever = DiffbotKnowledgeGraphRetriever(client=client, k=3)
    docs = retriever.invoke('type:Organization name:"Diffbot"')
    assert docs
    assert docs[0].page_content.strip()
    assert docs[0].metadata["id"]


async def test_knowledge_graph_tool() -> None:
    async with _async_client() as db:
        tool = DiffbotKnowledgeGraphTool(async_client=db)
        body = await tool.ainvoke({"query": INDUSTRY_QUERY, "size": 1})
    assert body["hits"] > 0
    assert body["data"]


def test_web_search_retriever(client: Diffbot) -> None:
    docs = DiffbotWebSearchRetriever(client=client, k=3).invoke("Diffbot")
    assert any(d.page_content.strip() and d.metadata.get("pageUrl") for d in docs)


def test_entities_tool(client: Diffbot) -> None:
    out = DiffbotEntitiesTool(client=client).invoke(
        {"text": "Diffbot is a company based in Menlo Park, California."}
    )
    assert out["entities"]


def test_chat_stream(client: Diffbot) -> None:
    llm = ChatDiffbot(client=client)
    answer = "".join(str(c.content) for c in llm.stream("What is Diffbot?"))
    assert answer.strip()

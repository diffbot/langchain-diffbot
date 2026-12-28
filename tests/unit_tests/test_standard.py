"""Conformance against the shared `langchain-tests` retriever suite, offline."""

from __future__ import annotations

import json
from typing import Any

import httpx
from diffbot import Diffbot, DiffbotAsync
from langchain_core.retrievers import BaseRetriever
from langchain_tests.integration_tests import RetrieversIntegrationTests

from langchain_diffbot import DiffbotKnowledgeGraphRetriever


def _dql(request: httpx.Request) -> httpx.Response:
    """A DQL endpoint that returns as many entities as `size` asks for."""
    size = json.loads(request.content)["size"]
    data = [
        {"score": 1.0, "entity": {"id": f"E{i}", "description": f"Company {i}"}}
        for i in range(size)
    ]
    return httpx.Response(200, json={"hits": 100, "data": data})


class TestDiffbotKnowledgeGraphRetriever(RetrieversIntegrationTests):
    @property
    def retriever_constructor(self) -> type[BaseRetriever]:
        return DiffbotKnowledgeGraphRetriever

    @property
    def retriever_constructor_params(self) -> dict[str, Any]:
        transport = httpx.MockTransport(_dql)
        return {
            "client": Diffbot(token="t", transport=transport),
            "async_client": DiffbotAsync(token="t", transport=transport),
        }

    @property
    def retriever_query_example(self) -> str:
        return "type:Organization"

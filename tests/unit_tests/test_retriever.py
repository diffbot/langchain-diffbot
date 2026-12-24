"""Unit tests for `DiffbotKnowledgeGraphRetriever` (no network)."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from diffbot import Diffbot, DiffbotAsync
from langchain_core.documents import Document

from langchain_diffbot import DiffbotKnowledgeGraphRetriever

# Diffbot SDK hardcodes the KG endpoint here (see diffbot/kg.py).
DQL_URL = "https://kg.diffbot.com/kg/v3/dql"

SAMPLE_BODY = {
    "data": [
        {
            "score": 1000.0,
            "entity": {
                "id": "E1",
                "type": "Organization",
                "name": "Acme AI",
                "description": "Boston-based AI company.",
                "homepageUri": "https://acme.example",
            },
            "entity_ctx": {},
        },
        {
            "score": 500.0,
            "entity": {
                "id": "E2",
                "type": "Organization",
                "name": "Beta Labs",
                "summary": "Robotics startup.",
            },
            "entity_ctx": {},
        },
    ]
}


def test_sync_call_requires_client() -> None:
    # No client supplied: construction succeeds, but the sync surface raises a
    # clear error when invoked (the component never builds a client itself).
    r = DiffbotKnowledgeGraphRetriever()
    with pytest.raises(ValueError, match="no sync client"):
        r.invoke("type:Organization")


async def test_async_call_requires_async_client() -> None:
    r = DiffbotKnowledgeGraphRetriever()
    with pytest.raises(ValueError, match="no async client"):
        await r.ainvoke("type:Organization")


@respx.mock
def test_invoke_maps_entities_to_documents() -> None:
    respx.post(f"{DQL_URL}").mock(return_value=httpx.Response(200, json=SAMPLE_BODY))
    r = DiffbotKnowledgeGraphRetriever(client=Diffbot(token="t"), k=2)
    docs = r.invoke("type:Organization")
    assert len(docs) == 2
    assert all(isinstance(d, Document) for d in docs)
    assert docs[0].page_content == "Boston-based AI company."
    assert docs[0].metadata["name"] == "Acme AI"
    # `description` should not leak into metadata (it's the page_content).
    assert "description" not in docs[0].metadata
    # Score from the outer hit rides along on metadata.
    assert docs[0].metadata["score"] == 1000.0
    # Fallback path: no description, uses summary.
    assert docs[1].page_content == "Robotics startup."


@respx.mock
def test_invoke_handles_flat_entity_shape() -> None:
    # Backwards-compat: some endpoints / mocks return entity fields at the
    # top level instead of nested under `entity`. The retriever should still
    # produce a usable Document.
    flat_body = {
        "data": [
            {"id": "E9", "type": "Organization", "name": "Flat Co", "description": "x"}
        ]
    }
    respx.post(f"{DQL_URL}").mock(return_value=httpx.Response(200, json=flat_body))
    r = DiffbotKnowledgeGraphRetriever(client=Diffbot(token="t"))
    [doc] = r.invoke("type:Organization")
    assert doc.page_content == "x"
    assert doc.metadata["name"] == "Flat Co"


@respx.mock
def test_invoke_k_kwarg_overrides_default() -> None:
    route = respx.post(f"{DQL_URL}").mock(
        return_value=httpx.Response(200, json=SAMPLE_BODY)
    )
    r = DiffbotKnowledgeGraphRetriever(client=Diffbot(token="t"), k=10)
    r.invoke("type:Organization", k=3)
    assert json.loads(route.calls.last.request.content)["size"] == 3


@respx.mock
def test_invoke_rejects_invalid_k() -> None:
    respx.post(f"{DQL_URL}").mock(return_value=httpx.Response(200, json=SAMPLE_BODY))
    r = DiffbotKnowledgeGraphRetriever(client=Diffbot(token="t"))
    with pytest.raises(ValueError, match="positive integer"):
        r.invoke("type:Organization", k=0)


@respx.mock
async def test_ainvoke_maps_entities_to_documents() -> None:
    respx.post(f"{DQL_URL}").mock(return_value=httpx.Response(200, json=SAMPLE_BODY))
    r = DiffbotKnowledgeGraphRetriever(async_client=DiffbotAsync(token="t"), k=2)
    docs = await r.ainvoke("type:Organization")
    assert [d.metadata["id"] for d in docs] == ["E1", "E2"]


FAT_BODY = {
    "data": [
        {
            "score": 1234.5,
            "entity": {
                "id": "E1",
                "type": "Organization",
                "name": "Acme AI",
                "description": "Boston-based AI company.",
                "homepageUri": "https://acme.example",
                "nbEmployees": 42,
                "suppliers": [{"name": "X"}, {"name": "Y"}],
                "industries": ["AI", "Robotics"],
                "tags": [{"label": "ML"}] * 100,
            },
            "entity_ctx": {},
        }
    ]
}


@respx.mock
def test_fields_projection_narrows_metadata() -> None:
    respx.post(f"{DQL_URL}").mock(return_value=httpx.Response(200, json=FAT_BODY))
    r = DiffbotKnowledgeGraphRetriever(
        client=Diffbot(token="t"),
        fields=["id", "name", "homepageUri", "nbEmployees"],
    )
    [doc] = r.invoke("type:Organization")
    assert doc.page_content == "Boston-based AI company."
    # `score` always rides along (it's an outer hit field, not part of the
    # projection allowlist).
    assert set(doc.metadata) == {"id", "name", "homepageUri", "nbEmployees", "score"}
    # Confirm noisy fields were dropped.
    assert "suppliers" not in doc.metadata
    assert "tags" not in doc.metadata


@respx.mock
def test_fields_excludes_chosen_content_field() -> None:
    # If `description` is in `fields` it should still be excluded from metadata
    # because it was promoted to `page_content`.
    respx.post(f"{DQL_URL}").mock(return_value=httpx.Response(200, json=FAT_BODY))
    r = DiffbotKnowledgeGraphRetriever(
        client=Diffbot(token="t"),
        fields=["id", "name", "description"],
    )
    [doc] = r.invoke("type:Organization")
    assert doc.page_content == "Boston-based AI company."
    assert "description" not in doc.metadata


@respx.mock
def test_content_fields_priority_is_configurable() -> None:
    body = {
        "data": [
            {
                "id": "E1",
                "name": "Acme",
                "description": "Long description.",
                "summary": "Short summary.",
            }
        ]
    }
    respx.post(f"{DQL_URL}").mock(return_value=httpx.Response(200, json=body))
    r = DiffbotKnowledgeGraphRetriever(
        client=Diffbot(token="t"),
        content_fields=["summary", "description", "name"],
    )
    [doc] = r.invoke("type:Organization")
    assert doc.page_content == "Short summary."
    # `summary` was consumed; `description` rides along in metadata.
    assert doc.metadata.get("description") == "Long description."
    assert "summary" not in doc.metadata


@respx.mock
def test_document_mapper_overrides_default() -> None:
    respx.post(f"{DQL_URL}").mock(return_value=httpx.Response(200, json=FAT_BODY))

    def mapper(entity: dict) -> Document:
        return Document(
            page_content=f"{entity['name']} ({entity['id']})",
            metadata={"id": entity["id"]},
        )

    r = DiffbotKnowledgeGraphRetriever(
        client=Diffbot(token="t"),
        # These should be ignored when document_mapper is set.
        fields=["nbEmployees"],
        content_fields=["description"],
        document_mapper=mapper,
    )
    [doc] = r.invoke("type:Organization")
    assert doc.page_content == "Acme AI (E1)"
    assert doc.metadata == {"id": "E1"}


@respx.mock
def test_sdk_kwargs_pass_through() -> None:
    # The SDK POSTs from_, filter, format, exportspec in the JSON body.
    # We don't want to assert the SDK's wire format byte-for-byte (that's its
    # job to test), but the params should at least show up.
    route = respx.post(DQL_URL).mock(return_value=httpx.Response(200, json=SAMPLE_BODY))
    with pytest.warns(DeprecationWarning, match="exportspec"):
        r = DiffbotKnowledgeGraphRetriever(
            client=Diffbot(token="t"),
            k=5,
            from_=10,
            filter="type:Organization",
            exportspec="csv-spec",
        )
    r.invoke("name:Acme")
    params = json.loads(route.calls.last.request.content)
    assert params["size"] == 5
    assert params["from"] == 10
    assert params["filter"] == "type:Organization"
    assert params["exportspec"] == "csv-spec"


@respx.mock
def test_client_is_reused_and_not_closed() -> None:
    # The component uses the supplied client as-is and never closes it. After two
    # retrieve calls the client should still be usable, and the same client can be
    # shared across components (one connection pool).
    respx.post(DQL_URL).mock(return_value=httpx.Response(200, json=SAMPLE_BODY))
    db = Diffbot(token="t", timeout=5.0)
    r = DiffbotKnowledgeGraphRetriever(client=db, k=1)
    r.invoke("name:Acme")
    r.invoke("name:Beta")
    # Direct SDK call still works — confirms we didn't close the user's client.
    assert isinstance(db.dql("name:Charlie", size=1), dict)
    db.close()


@respx.mock
async def test_null_data_returns_no_documents() -> None:
    respx.post(DQL_URL).mock(return_value=httpx.Response(200, json={"data": None}))
    r = DiffbotKnowledgeGraphRetriever(
        client=Diffbot(token="t"), async_client=DiffbotAsync(token="t")
    )
    assert r.invoke("q") == []
    assert await r.ainvoke("q") == []


@pytest.mark.parametrize("fmt", ["csv", "xlsx", "jsonl", "JSON"])
def test_non_json_format_rejected_at_construction(fmt: str) -> None:
    with pytest.raises(ValueError, match="not supported"):
        DiffbotKnowledgeGraphRetriever(client=Diffbot(token="t"), format=fmt)

"""Unit tests for the Diffbot tools (no network)."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx
from diffbot import Diffbot, DiffbotAsync
from diffbot.errors import APIError, DiffbotError
from langchain_core.load import dumpd

from langchain_diffbot import (
    DiffbotAskTool,
    DiffbotDQLProbeTool,
    DiffbotEntitiesTool,
    DiffbotExtractTool,
    DiffbotKnowledgeGraphTool,
    DiffbotOntologyTool,
    DiffbotWebSearchTool,
)
from langchain_diffbot._utils import normalize_web_url

ANALYZE_URL = "https://api.diffbot.com/v3/analyze"
WEB_SEARCH_URL = "https://llm.diffbot.com/api/v1/web_search"
NLP_URL = "https://nl.diffbot.com/v1/"
DQL_URL = "https://kg.diffbot.com/kg/v3/dql"
ONTOLOGY_URL = "https://kg.diffbot.com/kg/ontology"
ASK_URL = "https://llm.diffbot.com/rag/v1/chat/completions"

_FIXTURE_ONTOLOGY = {
    "types": {
        "Organization": {
            "fields": {
                "name": {"type": "String"},
                "location": {"type": "Location", "isComposite": True},
            }
        },
        "Person": {"fields": {"name": {"type": "String"}}},
    },
    "composites": {
        "Location": {"fields": {"city": {"type": "City", "isComposite": True}}}
    },
    "enums": {"Language": {"values": ["EN", "FR"]}},
    "taxonomies": {
        "OrganizationCategory": {
            "categories": [
                {
                    "name": "Technology",
                    "children": [{"name": "Semiconductor Companies"}],
                }
            ]
        }
    },
}


def _mock_ontology() -> respx.Route:
    return respx.get(ONTOLOGY_URL).mock(
        return_value=httpx.Response(200, json=_FIXTURE_ONTOLOGY)
    )


@respx.mock
def test_extract_tool_shapes_response() -> None:
    raw = {
        "objects": [
            {
                "text": "Hello world",
                "title": "Example",
                "type": "article",
                "pageUrl": "https://example.com",
                "resolvedPageUrl": "https://example.com/",
            }
        ]
    }
    respx.get(ANALYZE_URL).mock(return_value=httpx.Response(200, json=raw))
    tool = DiffbotExtractTool(client=Diffbot(token="t"))
    out = tool.invoke({"url": "https://example.com"})
    assert out["content"] == "Hello world"
    assert out["title"] == "Example"
    assert out["type"] == "article"
    assert out["resolvedPageUrl"] == "https://example.com/"


@respx.mock
def test_extract_tool_returns_structured_error_on_extraction_failure() -> None:
    # `extract` returns 200 with an `errorCode` body → SDK raises ExtractionError →
    # tool maps to a dict instead of bubbling the exception to the agent.
    respx.get(ANALYZE_URL).mock(
        return_value=httpx.Response(
            200, json={"errorCode": 500, "error": "could not fetch"}
        )
    )
    tool = DiffbotExtractTool(client=Diffbot(token="t"))
    out = tool.invoke({"url": "https://example.com"})
    assert out["errorCode"] == 500
    assert "could not fetch" in out["error"]


@respx.mock
def test_extract_tool_propagates_auth_error() -> None:
    respx.get(ANALYZE_URL).mock(
        return_value=httpx.Response(401, text='{"message": "bad token"}')
    )
    tool = DiffbotExtractTool(client=Diffbot(token="t"))
    try:
        tool.invoke({"url": "https://example.com"})
    except Exception as e:  # diffbot.errors.AuthError
        assert "401" in str(e)
    else:
        raise AssertionError("expected AuthError to propagate")


@respx.mock
def test_web_search_tool_returns_results_list() -> None:
    body = {
        "search_results": [
            {
                "score": 1.0,
                "title": "A",
                "pageUrl": "https://a.example",
                "content": "hi",
            }
        ]
    }
    respx.get(WEB_SEARCH_URL).mock(return_value=httpx.Response(200, json=body))
    tool = DiffbotWebSearchTool(client=Diffbot(token="t"))
    out = tool.invoke({"text": "anything", "num_results": 1})
    assert isinstance(out, list)
    assert out[0]["title"] == "A"


@respx.mock
def test_entities_tool_returns_response_dict() -> None:
    body = [
        {
            "entities": [{"name": "Apple", "type": "Organization", "id": "E1"}],
            "sentiment": 0.4,
        }
    ]
    respx.post(NLP_URL).mock(return_value=httpx.Response(200, json=body))
    tool = DiffbotEntitiesTool(client=Diffbot(token="t"))
    out = tool.invoke({"text": "Apple CEO ..."})
    assert out["entities"][0]["id"] == "E1"
    assert out["sentiment"] == 0.4


@respx.mock
def test_kg_tool_returns_raw_body() -> None:
    body = {"data": [{"score": 1.0, "entity": {"id": "E1", "name": "Acme"}}]}
    respx.post(DQL_URL).mock(return_value=httpx.Response(200, json=body))
    tool = DiffbotKnowledgeGraphTool(client=Diffbot(token="t"))
    out = tool.invoke({"query": "type:Organization", "size": 1})
    assert out["data"][0]["entity"]["id"] == "E1"


@respx.mock
def test_ontology_tool_lists_and_caches() -> None:
    route = _mock_ontology()
    tool = DiffbotOntologyTool(client=Diffbot(token="t"))
    assert tool.invoke({"op": "types"}) == ["Organization", "Person"]
    # Second call is served from the in-memory cache — no second HTTP fetch.
    assert tool.invoke({"op": "enums"}) == ["Language"]
    assert route.call_count == 1


@respx.mock
def test_ontology_tool_fields_and_taxonomy() -> None:
    _mock_ontology()
    tool = DiffbotOntologyTool(client=Diffbot(token="t"))
    fields = tool.invoke({"op": "fields", "name": "Organization"})
    assert "location: [Location] [isComposite]" in fields
    tax = tool.invoke(
        {"op": "taxonomy", "name": "OrganizationCategory", "search": "semi"}
    )
    assert tax == ["Semiconductor Companies"]


@respx.mock
def test_ontology_tool_returns_error_dict_on_unknown_type() -> None:
    _mock_ontology()
    tool = DiffbotOntologyTool(client=Diffbot(token="t"))
    out = tool.invoke({"op": "fields", "name": "Nope"})
    assert isinstance(out, dict)
    assert "error" in out
    out = tool.invoke({"op": "fields"})  # missing required name
    assert "error" in out


@respx.mock
def test_dql_probe_tool_returns_hit_counts() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["size"] == 0
        hits = 5 if "Diffbot" in body["query"] else 100
        return httpx.Response(200, json={"hits": hits, "results": 0})

    respx.post(DQL_URL).mock(side_effect=handler)
    tool = DiffbotDQLProbeTool(client=Diffbot(token="t"))
    out = tool.invoke(
        {"queries": ['type:Organization name:"Diffbot"', "type:Organization"]}
    )
    assert out == [
        {"query": 'type:Organization name:"Diffbot"', "hits": 5},
        {"query": "type:Organization", "hits": 100},
    ]


_ASK_SSE = (
    b'data: {"choices": [{"delta": {"content": "Diffbot was "}}]}\n'
    b'data: {"choices": [{"delta": {"content": "founded in 2008."}}]}\n'
    b"data: [DONE]\n"
)


@respx.mock
def test_ask_tool_aggregates_streamed_answer() -> None:
    respx.post(ASK_URL).mock(return_value=httpx.Response(200, content=_ASK_SSE))
    tool = DiffbotAskTool(client=Diffbot(token="t"))
    out = tool.invoke({"question": "When was Diffbot founded?"})
    assert out == "Diffbot was founded in 2008."


@respx.mock
def test_extract_tool_passes_extract_options() -> None:
    route = respx.get(ANALYZE_URL).mock(
        return_value=httpx.Response(200, json={"objects": [{"text": "x"}]})
    )
    tool = DiffbotExtractTool(
        client=Diffbot(token="t"),
        extract_options={"timeout": 5000, "fields": ["links", "meta"]},
    )
    tool.invoke({"url": "https://example.com"})
    params = route.calls.last.request.url.params
    assert params["timeout"] == "5000"
    assert params["fields"] == "links,meta"


@respx.mock
async def test_extract_tool_arun_passes_extract_options() -> None:
    route = respx.get(ANALYZE_URL).mock(
        return_value=httpx.Response(200, json={"objects": [{"text": "x"}]})
    )
    tool = DiffbotExtractTool(
        async_client=DiffbotAsync(token="t"),
        extract_options={"mode": "article", "timeout": 9000},
    )
    await tool.ainvoke({"url": "https://example.com"})
    params = route.calls.last.request.url.params
    assert params["mode"] == "article"
    assert params["timeout"] == "9000"


# --- extract -----------------------------------------------------------------


@pytest.mark.parametrize("field", ["content", "text", "markdown"])
@respx.mock
def test_extract_tool_reads_body_field(field: str) -> None:
    raw = {"objects": [{field: "body", "title": "T"}]}
    respx.get(ANALYZE_URL).mock(return_value=httpx.Response(200, json=raw))
    tool = DiffbotExtractTool(client=Diffbot(token="t"))
    assert tool.invoke({"url": "https://example.com"})["content"] == "body"


@respx.mock
async def test_extract_tool_reads_content_field_async() -> None:
    raw = {"objects": [{"content": "body"}]}
    respx.get(ANALYZE_URL).mock(return_value=httpx.Response(200, json=raw))
    tool = DiffbotExtractTool(async_client=DiffbotAsync(token="t"))
    out = await tool.ainvoke({"url": "https://example.com"})
    assert out["content"] == "body"


@respx.mock
def test_extract_tool_truncates_content() -> None:
    raw = {"objects": [{"content": "x" * 30}]}
    respx.get(ANALYZE_URL).mock(return_value=httpx.Response(200, json=raw))
    tool = DiffbotExtractTool(client=Diffbot(token="t"), max_content_chars=10)
    out = tool.invoke({"url": "https://example.com"})
    assert out["content"] == "x" * 10 + "... [truncated 20 characters]"


_BAD_APIS = [
    "../v4/account",
    "%2e%2e/v4/account",
    "crawl",
    "crawl?name=j&delete=1",
    "analyze#x",
]
_BAD_URLS = [
    "",
    "   ",
    "file:///etc/passwd",
    "ftp://example.com",
    "https://",
    "https://user:pw@example.com",
    "user:pw@example.com",
    "javascript:alert(1)",
    "http://127.0.0.1",
    "http://169.254.169.254/latest/meta-data/",
    "localhost:8080",
]


@pytest.mark.parametrize(
    "args",
    [{"url": "https://example.com", "api": api} for api in _BAD_APIS]
    + [{"url": url} for url in _BAD_URLS],
)
@respx.mock(assert_all_called=False)
async def test_extract_tool_rejects_input_without_a_request(
    args: dict[str, str], respx_mock: respx.MockRouter
) -> None:
    route = respx_mock.route().mock(return_value=httpx.Response(200, json={}))
    tool = DiffbotExtractTool(
        client=Diffbot(token="t"), async_client=DiffbotAsync(token="t")
    )
    for out in (tool.invoke(args), await tool.ainvoke(args)):
        assert out["errorCode"] == 400
        assert out["error"]
    assert route.call_count == 0


@pytest.mark.parametrize(
    ("given", "sent"),
    [
        ("example.com/a", "https://example.com/a"),
        ("httpbin.org", "https://httpbin.org"),
        ("HTTP://example.com", "http://example.com"),
    ],
)
@respx.mock
def test_extract_tool_normalizes_urls(given: str, sent: str) -> None:
    route = respx.get(ANALYZE_URL).mock(return_value=httpx.Response(200, json={}))
    DiffbotExtractTool(client=Diffbot(token="t")).invoke({"url": given})
    assert route.calls.last.request.url.params["url"] == sent


@respx.mock
def test_extract_tool_allows_developer_custom_api() -> None:
    route = respx.get("https://api.diffbot.com/v3/myapi").mock(
        return_value=httpx.Response(200, json={})
    )
    tool = DiffbotExtractTool(client=Diffbot(token="t"), custom_apis=["myapi"])
    tool.invoke({"url": "https://example.com", "api": "myapi"})
    assert route.called


@pytest.mark.parametrize("name", ["crawl", "bulk", "account", "../x", "a?b"])
def test_extract_tool_rejects_unsafe_custom_api(name: str) -> None:
    with pytest.raises(ValueError, match="not an allowed"):
        DiffbotExtractTool(client=Diffbot(token="t"), custom_apis=[name])


@pytest.mark.parametrize("key", ["url", "api", "fmt"])
def test_extract_tool_rejects_reserved_options(key: str) -> None:
    with pytest.raises(ValueError, match="extract_options may not set"):
        DiffbotExtractTool(client=Diffbot(token="t"), extract_options={key: "x"})


def test_extract_tool_hides_secrets() -> None:
    tool = DiffbotExtractTool(
        client=Diffbot(token="secret-token"),
        extract_options={"extra": {"proxyAuth": "user:hunter2"}},
    )
    for text in (repr(tool), json.dumps(dumpd(tool))):
        assert "hunter2" not in text
        assert "secret-token" not in text


# --- bounds ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool_cls", "args"),
    [
        (DiffbotKnowledgeGraphTool, {"query": "q", "size": -1}),
        (DiffbotKnowledgeGraphTool, {"query": "q", "size": 0}),
        (DiffbotKnowledgeGraphTool, {"query": "q", "size": 101}),
        (DiffbotKnowledgeGraphTool, {"query": "q", "from_": -1}),
        (DiffbotWebSearchTool, {"text": "q", "num_results": 0}),
        (DiffbotWebSearchTool, {"text": "q", "num_results": 101}),
        (DiffbotWebSearchTool, {"text": "q", "max_tokens": 0}),
        (DiffbotDQLProbeTool, {"queries": []}),
        (DiffbotDQLProbeTool, {"queries": ["q"] * 21}),
        (DiffbotDQLProbeTool, {"queries": ["q"], "workers": 0}),
        (DiffbotDQLProbeTool, {"queries": ["q"], "workers": 9}),
    ],
)
@respx.mock(assert_all_called=False)
async def test_out_of_range_input_sends_nothing(
    tool_cls: type, args: dict, respx_mock: respx.MockRouter
) -> None:
    route = respx_mock.route().mock(return_value=httpx.Response(200, json={}))
    tool = tool_cls(client=Diffbot(token="t"), async_client=DiffbotAsync(token="t"))
    with pytest.raises(ValueError):
        tool.invoke(args)
    # The timeout guards the `workers=0` case, which used to hang.
    with pytest.raises(ValueError):
        await asyncio.wait_for(tool.ainvoke(args), timeout=5)
    assert route.call_count == 0


# --- errors ------------------------------------------------------------------


@respx.mock
async def test_kg_tool_returns_error_dict_on_bad_query() -> None:
    respx.post(DQL_URL).mock(
        return_value=httpx.Response(400, json={"message": "syntax error"})
    )
    tool = DiffbotKnowledgeGraphTool(
        client=Diffbot(token="t"), async_client=DiffbotAsync(token="t")
    )
    args = {"query": "type:("}
    for out in (tool.invoke(args), await tool.ainvoke(args)):
        assert out["statusCode"] == 400
        assert "syntax error" in out["error"]
    # An agent's tool call gets a message back rather than an exception.
    message = tool.invoke(
        {"name": tool.name, "args": args, "id": "1", "type": "tool_call"}
    )
    assert "syntax error" in message.content


@pytest.mark.parametrize("status", [401, 403, 429, 500])
@respx.mock
def test_infra_errors_still_raise(status: int) -> None:
    respx.post(DQL_URL).mock(return_value=httpx.Response(status, json={}))
    respx.get(ANALYZE_URL).mock(return_value=httpx.Response(status, json={}))
    db = Diffbot(token="t", retry=False)
    with pytest.raises(APIError):
        DiffbotKnowledgeGraphTool(client=db).invoke({"query": "q"})
    with pytest.raises(APIError):
        DiffbotDQLProbeTool(client=db).invoke({"queries": ["q"]})
    with pytest.raises(APIError):
        DiffbotExtractTool(client=db).invoke({"url": "https://example.com"})


@respx.mock
def test_extract_tool_returns_error_dict_on_4xx() -> None:
    respx.get(ANALYZE_URL).mock(
        return_value=httpx.Response(400, json={"error": "nope"})
    )
    tool = DiffbotExtractTool(client=Diffbot(token="t"))
    assert tool.invoke({"url": "https://example.com"})["statusCode"] == 400


def _probe_handler(request: httpx.Request) -> httpx.Response:
    if json.loads(request.content)["query"] == "bad":
        return httpx.Response(400, json={"message": "syntax error"})
    return httpx.Response(200, json={"hits": 7})


@respx.mock
async def test_probe_keeps_other_counts_when_one_query_fails() -> None:
    respx.post(DQL_URL).mock(side_effect=_probe_handler)
    tool = DiffbotDQLProbeTool(
        client=Diffbot(token="t"), async_client=DiffbotAsync(token="t")
    )
    args = {"queries": ["a", "bad", "b"], "workers": 1}
    for out in (tool.invoke(args), await tool.ainvoke(args)):
        assert [r["hits"] for r in out] == [7, None, 7]
        assert out[1]["statusCode"] == 400
        assert "syntax error" in out[1]["error"]


@respx.mock
async def test_ask_tool_raises_on_empty_answer() -> None:
    body = b'data: {"error": "boom"}\ndata: [DONE]\n'
    respx.post(ASK_URL).mock(return_value=httpx.Response(200, content=body))
    tool = DiffbotAskTool(
        client=Diffbot(token="t"), async_client=DiffbotAsync(token="t")
    )
    with pytest.raises(DiffbotError, match="no answer"):
        tool.invoke({"question": "q"})
    with pytest.raises(DiffbotError, match="no answer"):
        await tool.ainvoke({"question": "q"})


# --- output caps -------------------------------------------------------------


@respx.mock
def test_web_search_tool_truncates_content() -> None:
    body = {"search_results": [{"content": "x" * 30, "title": "y" * 30}]}
    respx.get(WEB_SEARCH_URL).mock(return_value=httpx.Response(200, json=body))
    tool = DiffbotWebSearchTool(client=Diffbot(token="t"), max_content_chars=10)
    [result] = tool.invoke({"text": "q"})
    assert result["content"] == "x" * 10 + "... [truncated 20 characters]"
    assert result["title"] == "y" * 30


@respx.mock
def test_web_search_tool_handles_null_results() -> None:
    respx.get(WEB_SEARCH_URL).mock(
        return_value=httpx.Response(200, json={"search_results": None})
    )
    assert DiffbotWebSearchTool(client=Diffbot(token="t")).invoke({"text": "q"}) == []


@respx.mock
def test_kg_tool_fields_allowlist() -> None:
    body = {
        "hits": 1,
        "data": [
            {
                "score": 1.0,
                "entity": {"id": "E1", "name": "Acme", "tags": [1]},
                "entity_ctx": {"big": 1},
            }
        ],
    }
    respx.post(DQL_URL).mock(return_value=httpx.Response(200, json=body))
    tool = DiffbotKnowledgeGraphTool(client=Diffbot(token="t"), fields=["id", "name"])
    out = tool.invoke({"query": "q"})
    assert out["hits"] == 1
    assert out["data"] == [{"score": 1.0, "entity": {"id": "E1", "name": "Acme"}}]


# --- ontology ----------------------------------------------------------------


@pytest.mark.parametrize("pattern", ["(", r"(\w+\s?)+!"])
@respx.mock
async def test_ontology_filters_are_plain_text(pattern: str) -> None:
    long_name = "a" * 60
    ontology = {
        "types": {"T": {"fields": {long_name: {"type": "String"}}}},
        "taxonomies": {"X": {"categories": [{"name": long_name}]}},
    }
    respx.get(ONTOLOGY_URL).mock(return_value=httpx.Response(200, json=ontology))
    tool = DiffbotOntologyTool(async_client=DiffbotAsync(token="t"))
    for args in (
        {"op": "search", "name": pattern},
        {"op": "fields", "name": "T", "search": pattern},
        {"op": "taxonomy", "name": "X", "search": pattern},
    ):
        assert await asyncio.wait_for(tool.ainvoke(args), timeout=5) == []


@respx.mock
def test_ontology_tool_truncates_long_lists() -> None:
    _mock_ontology()
    tool = DiffbotOntologyTool(client=Diffbot(token="t"), max_items=1)
    assert tool.invoke({"op": "types"}) == [
        "Organization",
        "... (1 more truncated; narrow with `search`)",
    ]


# --- private hosts -----------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    [
        # IPv4, including shorthand, integer, hex and octal spellings.
        "127.0.0.1",
        "127.0.0.1.",
        "127.1",
        "2130706433",
        "0x7f000001",
        "0X7F.1",
        "017700000001",
        "0177.0.0.1",
        "0",
        "0.0.0.0",
        "10.0.0.5",
        "172.16.0.1",
        "192.168.1.1",
        "100.64.0.1",
        "224.0.0.1",
        "255.255.255.255",
        # Cloud metadata.
        "169.254.169.254",
        "2852039166",
        "0xa9fea9fe",
        "100.100.100.200",
        "168.63.129.16",
        "192.0.0.192",
        "[fd00:ec2::254]",
        "metadata",
        "metadata.google.internal",
        # IPv6, including forms that wrap an IPv4 address.
        "[::1]",
        "[::]",
        "[fe80::1]",
        "[fe80::1%25eth0]",
        "[fc00::1]",
        "[fec0::1]",
        "[ff02::1]",
        "[::ffff:127.0.0.1]",
        "[::ffff:7f00:1]",
        "[::ffff:169.254.169.254]",
        "[::127.0.0.1]",
        "[64:ff9b::7f00:1]",
        "[2002:7f00:1::]",
        # Internal names.
        "localhost",
        "LOCALHOST.",
        "foo.localhost",
        "localhost.localdomain",
        "printer.local",
        "router.home.arpa",
        "intranet",
        # Disguises.
        "\uff11\uff12\uff17.0.0.1",  # fullwidth digits
        "127\u30020\u30020\u30021",  # ideographic full stops
        "local\u00adhost",  # soft hyphen
        "%31%32%37.0.0.1",
        "127.0.0.1\\.example.com",
        "127.0\t.0.1",
        "exa\nmple.com",
        # Numeric hosts that are not addresses.
        "256.256.256.256",
        "1.2.3.4.5",
        "08.0.0.1",
    ],
)
def test_normalize_web_url_refuses_non_public_hosts(host: str) -> None:
    for url in (f"http://{host}/path", f"{host}/path"):
        assert normalize_web_url(url) is None, url


@pytest.mark.parametrize(
    "host",
    [
        "example.com",
        "sub.example.co.uk:8080",
        "localhost.example.com",
        "1password.com",
        "b\u00fccher.de",
        "8.8.8.8",
        "134744072",  # 8.8.8.8 as an integer
        "[2606:4700:4700::1111]",
        "[2606:4700:4700::1111]:443",
        "[::ffff:8.8.8.8]",
    ],
)
def test_normalize_web_url_allows_public_hosts(host: str) -> None:
    url = f"https://{host}/a?next=http://127.0.0.1"
    assert normalize_web_url(url) == url


# --- token scrubbing ---------------------------------------------------------

SECRET = "0123456789abcdef0123456789abcdef"
_ECHO = f"bad request GET /v3/analyze?token={SECRET}&url=x; key {SECRET} rejected"


def _echo_bodies() -> list[dict]:
    return [
        {"json": {"message": _ECHO}},
        {"json": {"error": _ECHO}},
        {"text": _ECHO},
        # The token straddles the point where the SDK truncates a raw body.
        {"text": "x" * 190 + SECRET},
        {"text": "x" * 185 + f"?token={SECRET}"},
    ]


@pytest.mark.parametrize(
    "body", _echo_bodies(), ids=["message", "error", "text", "cut", "cut-param"]
)
@respx.mock
async def test_api_error_dicts_scrub_the_token(body: dict) -> None:
    respx.get(ANALYZE_URL).mock(return_value=httpx.Response(400, **body))
    respx.post(DQL_URL).mock(return_value=httpx.Response(400, **body))
    clients = {
        "client": Diffbot(token=SECRET),
        "async_client": DiffbotAsync(token=SECRET),
    }
    calls = [
        (DiffbotExtractTool(**clients), {"url": "https://example.com"}),
        (DiffbotKnowledgeGraphTool(**clients), {"query": "q"}),
        (DiffbotDQLProbeTool(**clients), {"queries": ["q"]}),
    ]
    for tool, args in calls:
        for out in (tool.invoke(args), await tool.ainvoke(args)):
            text = json.dumps(out)
            assert SECRET[:8] not in text
            assert "Diffbot API error 400" in text


@respx.mock
async def test_extraction_error_dict_scrubs_the_token() -> None:
    body = {"errorCode": 500, "error": _ECHO}
    respx.get(ANALYZE_URL).mock(return_value=httpx.Response(200, json=body))
    tool = DiffbotExtractTool(
        client=Diffbot(token=SECRET), async_client=DiffbotAsync(token=SECRET)
    )
    args = {"url": "https://example.com"}
    for out in (tool.invoke(args), await tool.ainvoke(args)):
        assert SECRET not in out["error"]
        assert "token=REDACTED&url=x; key REDACTED rejected" in out["error"]
        assert out["errorCode"] == 500


@respx.mock
def test_error_dict_scrubs_other_token_params() -> None:
    echo = "retry with ?token=someone-elses&x=1 or token%3Dabc123"
    respx.get(ANALYZE_URL).mock(return_value=httpx.Response(400, text=echo))
    tool = DiffbotExtractTool(client=Diffbot(token="t"))
    out = tool.invoke({"url": "https://example.com"})
    assert out["error"].endswith("retry with ?token=REDACTED&x=1 or token%3DREDACTED")

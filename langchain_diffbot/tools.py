"""Diffbot tools — agent-callable wrappers around individual SDK methods.

Each tool is a thin BaseTool around one `diffbot` method. Args schemas mirror
the SDK signatures one-for-one so agents calling these tools see the same
shape as a direct SDK call.
"""

from __future__ import annotations

import asyncio
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal

from diffbot import Ontology
from diffbot.errors import APIError, DiffbotError, ExtractionError
from langchain_core.callbacks import (
    AsyncCallbackManagerForToolRun,
    CallbackManagerForToolRun,
)
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field, PrivateAttr, field_validator

from langchain_diffbot._base import _BaseDiffbotComponent
from langchain_diffbot._utils import (
    BUILTIN_EXTRACT_APIS,
    api_error_result,
    check_api_name,
    check_extract_options,
    extract_body,
    is_infra_error,
    normalize_web_url,
    scrub_token,
    truncate,
)

_NO_ANSWER = "Diffbot `ask` returned no answer text."


class _DiffbotExtractInput(BaseModel):
    url: str = Field(description="URL to extract structured content from.")
    api: str = Field(
        default="analyze",
        description=(
            "Diffbot extract API to call. Defaults to `analyze` "
            "(auto-detects content type). One of: "
            f"{', '.join(BUILTIN_EXTRACT_APIS)}."
        ),
    )
    fmt: str = Field(
        default="markdown",
        description="Output format. `markdown` uses Diffbot's LLM-optimized mode.",
    )


class DiffbotExtractTool(_BaseDiffbotComponent, BaseTool):
    """Tool that extracts structured content from a URL via Diffbot's analyze API.

    Returns a small dict so the agent doesn't have to wade through the full
    raw response. On extraction failure (a 200 response with an `errorCode`
    body) returns a structured error dict instead of raising, so the agent
    can react. So do a disallowed `api`, an unusable URL and other 4xx
    responses. Auth / rate-limit / server errors propagate as exceptions —
    those are infra problems, not per-call signals.
    """

    name: str = "diffbot_extract"
    description: str = (
        "Extract structured content (title, text, type, resolved URL) from a "
        "single web page. Use for reading the contents of a known URL."
    )
    args_schema: type[BaseModel] = _DiffbotExtractInput

    extract_options: dict[str, Any] = Field(default_factory=dict, repr=False)
    """Keyword options forwarded to `Diffbot.extract` on every call.

    Any of the SDK's extract options (`timeout`, `mode`, `fields`, `fallback`,
    `discussion`, `paging`, `max_pages`, `natural_language`,
    `summary_num_sentences`, `max_tags`, `tag_confidence`,
    `category_confidence`, `use_proxy`, `extra`). Empty by default. Set by the
    developer, not the agent. `url`, `api` and `fmt` are rejected.
    """

    custom_apis: list[str] = Field(default_factory=list)
    """Extra API names (e.g. your Custom APIs) the `api` argument may use.

    The built-in extract APIs are always allowed. Set by the developer.
    """

    max_content_chars: int | None = Field(default=20_000, gt=0)
    """Cap on the returned `content`, in characters. `None` disables it."""

    @field_validator("extract_options")
    @classmethod
    def _check_options(cls, v: dict[str, Any]) -> dict[str, Any]:
        return check_extract_options(v)

    @field_validator("custom_apis")
    @classmethod
    def _check_custom_apis(cls, v: list[str]) -> list[str]:
        return [check_api_name(name) for name in v]

    def _check_input(self, url: str, api: str) -> tuple[str, dict[str, Any] | None]:
        """Return the URL to send, or an error dict if the call must not be made."""
        allowed = (*BUILTIN_EXTRACT_APIS, *self.custom_apis)
        if api not in allowed:
            error = f"Unsupported api {api!r}. Use one of: {', '.join(allowed)}."
            return url, {"error": error, "errorCode": 400}
        normalized = normalize_web_url(url)
        if normalized is None:
            error = "`url` must be a public http(s) URL without credentials."
            return url, {"error": error, "errorCode": 400}
        return normalized, None

    def _shape_response(self, raw: dict[str, Any]) -> dict[str, Any]:
        objects = raw.get("objects") or []
        first = objects[0] if objects else {}
        return {
            "content": truncate(extract_body(raw), self.max_content_chars),
            "title": first.get("title") or raw.get("title"),
            "pageUrl": first.get("pageUrl") or raw.get("url"),
            "resolvedPageUrl": first.get("resolvedPageUrl"),
            "type": first.get("type") or raw.get("type"),
        }

    def _run(
        self,
        url: str,
        api: str = "analyze",
        fmt: str = "markdown",
        run_manager: CallbackManagerForToolRun | None = None,
    ) -> dict[str, Any]:
        url, error = self._check_input(url, api)
        if error is not None:
            return error
        try:
            with self._sync_db() as db:
                raw = db.extract(url, api=api, fmt=fmt, **self.extract_options)
        except ExtractionError as e:
            return {"error": scrub_token(str(e), db.token), "errorCode": e.error_code}
        except APIError as e:
            if is_infra_error(e):
                raise
            return api_error_result(e, db.token)
        return self._shape_response(raw)

    async def _arun(
        self,
        url: str,
        api: str = "analyze",
        fmt: str = "markdown",
        run_manager: AsyncCallbackManagerForToolRun | None = None,
    ) -> dict[str, Any]:
        url, error = self._check_input(url, api)
        if error is not None:
            return error
        try:
            async with self._async_db() as db:
                raw = await db.extract(url, api=api, fmt=fmt, **self.extract_options)
        except ExtractionError as e:
            return {"error": scrub_token(str(e), db.token), "errorCode": e.error_code}
        except APIError as e:
            if is_infra_error(e):
                raise
            return api_error_result(e, db.token)
        return self._shape_response(raw)


class _DiffbotWebSearchInput(BaseModel):
    text: str = Field(description="Natural-language search query.")
    num_results: int | None = Field(
        default=None,
        ge=1,
        le=100,
        description="Max results to return (1-100). Server default if unset.",
    )
    max_tokens: int | None = Field(
        default=None, ge=1, description="Optional total content-token cap."
    )


class DiffbotWebSearchTool(_BaseDiffbotComponent, BaseTool):
    """Tool that performs a Diffbot web search and returns the raw result list.

    Use this when the agent needs the search results as-is (with score, title,
    pageUrl, content). For LangChain `Document` output use
    `DiffbotWebSearchRetriever` instead.
    """

    name: str = "diffbot_web_search"
    description: str = (
        "Search the web via Diffbot. Returns a list of results, each with "
        "title, pageUrl, score, and content."
    )
    args_schema: type[BaseModel] = _DiffbotWebSearchInput

    max_content_chars: int | None = Field(default=5_000, gt=0)
    """Cap on each result's `content` and `snippet`. `None` disables it."""

    def _shape_results(self, body: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            {
                key: truncate(value, self.max_content_chars)
                if key in ("content", "snippet") and isinstance(value, str)
                else value
                for key, value in result.items()
            }
            for result in body.get("search_results") or []
        ]

    def _run(
        self,
        text: str,
        num_results: int | None = None,
        max_tokens: int | None = None,
        run_manager: CallbackManagerForToolRun | None = None,
    ) -> list[dict[str, Any]]:
        with self._sync_db() as db:
            body = db.web_search(text, num_results=num_results, max_tokens=max_tokens)
        return self._shape_results(body)

    async def _arun(
        self,
        text: str,
        num_results: int | None = None,
        max_tokens: int | None = None,
        run_manager: AsyncCallbackManagerForToolRun | None = None,
    ) -> list[dict[str, Any]]:
        async with self._async_db() as db:
            body = await db.web_search(
                text, num_results=num_results, max_tokens=max_tokens
            )
        return self._shape_results(body)


class _DiffbotEntitiesInput(BaseModel):
    text: str = Field(description="Text to extract entities and sentiment from.")
    lang: str = Field(default="auto", description="Language hint (`auto` to detect).")


class DiffbotEntitiesTool(_BaseDiffbotComponent, BaseTool):
    """Tool that identifies entities and sentiment in text via Diffbot NLP.

    Returns the SDK response dict as-is — it's small (entity list + sentiment).
    Entity IDs in the response can be looked up in the KG via
    `DiffbotKnowledgeGraphTool` or `DiffbotKnowledgeGraphRetriever` using
    `id:or("id1","id2",...)`.
    """

    name: str = "diffbot_entities"
    description: str = (
        "Identify entities (people, organizations, places, ...) and sentiment "
        "in a piece of text. Returns entity IDs that can be looked up in the "
        "Diffbot Knowledge Graph."
    )
    args_schema: type[BaseModel] = _DiffbotEntitiesInput

    def _run(
        self,
        text: str,
        lang: str = "auto",
        run_manager: CallbackManagerForToolRun | None = None,
    ) -> dict[str, Any]:
        with self._sync_db() as db:
            return db.entities(text, lang=lang)

    async def _arun(
        self,
        text: str,
        lang: str = "auto",
        run_manager: AsyncCallbackManagerForToolRun | None = None,
    ) -> dict[str, Any]:
        async with self._async_db() as db:
            return await db.entities(text, lang=lang)


class _DiffbotDQLInput(BaseModel):
    query: str = Field(
        description='DQL query, e.g. `type:Organization name:"Diffbot"`.'
    )
    size: int = Field(default=10, ge=1, le=100, description="Max results (1-100).")
    from_: int = Field(default=0, ge=0, description="Result offset.")
    filter: str | None = Field(
        default=None, description="Optional DQL filter expression."
    )


class DiffbotKnowledgeGraphTool(_BaseDiffbotComponent, BaseTool):
    """Tool that runs a DQL query against the Diffbot Knowledge Graph.

    Returns the raw response dict (with `data`, `hits`, etc.). For LangChain
    `Document` output use `DiffbotKnowledgeGraphRetriever` instead.

    Best for agents that have been instructed in DQL syntax. A rejected query
    (a 4xx other than auth / rate limit) returns `{"error", "statusCode"}` so
    the agent can fix it.
    """

    name: str = "diffbot_knowledge_graph"
    description: str = (
        "Query the Diffbot Knowledge Graph with a DQL expression "
        '(e.g. `type:Organization location.city.name:"Boston"`). '
        "Returns the raw response — use only if you know DQL syntax."
    )
    args_schema: type[BaseModel] = _DiffbotDQLInput

    fields: list[str] | None = None
    """Allowlist of top-level entity keys to keep in each result.

    `None` (default) returns entities unchanged. Full entities can run
    thousands of tokens each. Set by the developer.
    """

    def _project(self, hit: Any) -> Any:
        if self.fields is None or not isinstance(hit, dict):
            return hit
        entity = hit.get("entity")
        if isinstance(entity, dict):
            # `entity_ctx` can be as large as the entity itself.
            outer = {k: v for k, v in hit.items() if k != "entity_ctx"}
            return {**outer, "entity": self._project(entity)}
        if "id" not in hit:
            return hit  # Not an entity (e.g. a facet bucket).
        return {k: hit[k] for k in self.fields if k in hit}

    def _shape_body(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            msg = "Unexpected non-JSON DQL response."
            raise TypeError(msg)
        if self.fields is None or not body.get("data"):
            return body
        return {**body, "data": [self._project(h) for h in body["data"]]}

    def _run(
        self,
        query: str,
        size: int = 10,
        from_: int = 0,
        filter: str | None = None,
        run_manager: CallbackManagerForToolRun | None = None,
    ) -> dict[str, Any]:
        try:
            with self._sync_db() as db:
                body = db.dql(query, size=size, from_=from_, filter=filter)
        except APIError as e:
            if is_infra_error(e):
                raise
            return api_error_result(e, db.token)
        return self._shape_body(body)

    async def _arun(
        self,
        query: str,
        size: int = 10,
        from_: int = 0,
        filter: str | None = None,
        run_manager: AsyncCallbackManagerForToolRun | None = None,
    ) -> dict[str, Any]:
        try:
            async with self._async_db() as db:
                body = await db.dql(query, size=size, from_=from_, filter=filter)
        except APIError as e:
            if is_infra_error(e):
                raise
            return api_error_result(e, db.token)
        return self._shape_body(body)


_OntologyOp = Literal[
    "types", "composites", "enums", "taxonomies", "fields", "taxonomy", "enum", "search"
]


def _ontology_lookup(
    ont: Ontology, op: str, name: str | None, search: str | None
) -> list[str] | dict[str, str]:
    """Run one ontology navigation op, returning a list or a recoverable error dict.

    Model-supplied filters are matched as literal, case-insensitive substrings:
    the SDK compiles them as regexes, and a pathological pattern would hang the
    process.

    `KeyError` (unknown type/taxonomy/enum) and missing-argument `ValueError`s are
    returned as `{"error": ...}` so the agent can correct itself and retry rather
    than the tool call raising.
    """
    if search:
        search = re.escape(search)
    try:
        if op == "types":
            return ont.types()
        if op == "composites":
            return ont.composites()
        if op == "enums":
            return ont.enums()
        if op == "taxonomies":
            return ont.taxonomies()
        if op == "fields":
            if not name:
                msg = "op='fields' requires `name` (the entity type or composite)."
                raise ValueError(msg)
            fields = ont.fields_for(name)
            return [
                Ontology.format_field(n, m)
                for n, m in Ontology.filter_fields(fields, search)
            ]
        if op == "taxonomy":
            if not name:
                msg = "op='taxonomy' requires `name` (the taxonomy)."
                raise ValueError(msg)
            return ont.taxonomy_values(name, search)
        if op == "enum":
            if not name:
                msg = "op='enum' requires `name` (the enum)."
                raise ValueError(msg)
            return ont.enum_values(name)
        if op == "search":
            if not name:
                msg = "op='search' requires `name` (the substring to match)."
                raise ValueError(msg)
            return ont.find_named(re.escape(name))
        msg = f"Unknown op {op!r}."
        raise ValueError(msg)
    except (KeyError, ValueError) as exc:
        return {
            "error": str(exc).strip('"'),
            "hint": (
                "Valid ops: types, composites, enums, taxonomies, fields, "
                "taxonomy, enum, search. List names first (e.g. op='types') "
                "before drilling into fields/taxonomy/enum."
            ),
        }


class _DiffbotOntologyInput(BaseModel):
    op: _OntologyOp = Field(
        description=(
            "Which part of the ontology to inspect: `types`/`composites`/`enums`/"
            "`taxonomies` list names; `fields` lists the fields of a type or "
            "composite; `taxonomy`/`enum` list a named taxonomy's/enum's values; "
            "`search` matches any name anywhere in the ontology by substring."
        )
    )
    name: str | None = Field(
        default=None,
        description=(
            "Target name for `fields` (a type/composite), `taxonomy`, or `enum`; "
            "the substring to find for `search`. Unused by the list ops."
        ),
    )
    search: str | None = Field(
        default=None,
        description=(
            "Optional case-insensitive substring to filter `fields` or `taxonomy` "
            "results."
        ),
    )


class DiffbotOntologyTool(_BaseDiffbotComponent, BaseTool):
    """Tool that navigates the Diffbot Knowledge Graph ontology.

    Lets an agent discover real entity types, field paths, taxonomy values, and
    enum values *before* writing a DQL query — so it constructs valid queries
    instead of guessing field names. The ontology is fetched once over HTTP via
    `Diffbot.dql_fetch_ontology()` and cached in memory on the tool instance for
    the rest of its lifetime.
    """

    name: str = "diffbot_ontology"
    description: str = (
        "Inspect the Diffbot Knowledge Graph schema to build valid DQL. Ops: "
        "`types`/`composites`/`enums`/`taxonomies` (list names), `fields` "
        "(fields of a type/composite — pass `name`), `taxonomy`/`enum` (values "
        "of a named taxonomy/enum — pass `name`), `search` (substring match over "
        "all names — pass the text as `name`). Look fields up here before "
        "writing a DQL query."
    )
    args_schema: type[BaseModel] = _DiffbotOntologyInput

    max_items: int | None = Field(default=300, gt=0)
    """Cap on returned list length. `None` disables it."""

    _ontology: Ontology | None = PrivateAttr(default=None)

    def _cap(self, result: list[str] | dict[str, str]) -> list[str] | dict[str, str]:
        if (
            self.max_items is None
            or not isinstance(result, list)
            or len(result) <= self.max_items
        ):
            return result
        more = len(result) - self.max_items
        marker = f"... ({more} more truncated; narrow with `search`)"
        return [*result[: self.max_items], marker]

    def _run(
        self,
        op: str,
        name: str | None = None,
        search: str | None = None,
        run_manager: CallbackManagerForToolRun | None = None,
    ) -> list[str] | dict[str, str]:
        if self._ontology is None:
            with self._sync_db() as db:
                self._ontology = db.dql_fetch_ontology()
        return self._cap(_ontology_lookup(self._ontology, op, name, search))

    async def _arun(
        self,
        op: str,
        name: str | None = None,
        search: str | None = None,
        run_manager: AsyncCallbackManagerForToolRun | None = None,
    ) -> list[str] | dict[str, str]:
        if self._ontology is None:
            async with self._async_db() as db:
                self._ontology = await db.dql_fetch_ontology()
        return self._cap(_ontology_lookup(self._ontology, op, name, search))


class _DiffbotAskInput(BaseModel):
    question: str = Field(
        description="Natural-language question for Diffbot's RAG LLM."
    )


class DiffbotAskTool(_BaseDiffbotComponent, BaseTool):
    """Tool that asks Diffbot's LLM RAG (`ask`) endpoint a natural-language question.

    Where `DiffbotKnowledgeGraphTool` runs a precise DQL query, this delegates a
    fuzzy question to Diffbot's own LLM — grounded in the Knowledge Graph and the
    live web — and returns a synthesized answer. Drop it into any tool-calling
    agent so the agent can *consult* Diffbot for things it can't express in DQL.

    The SDK streams the answer; this tool aggregates the stream into a single
    string (use `ChatDiffbot` when you want the chat-model surface with streaming).
    A stream that carries no text raises `diffbot.errors.DiffbotError`.
    """

    name: str = "diffbot_ask"
    description: str = (
        "Ask Diffbot's LLM a natural-language question. It answers using "
        "Diffbot's Knowledge Graph and a live web search, returning a synthesized "
        "answer with sources. Use for open-ended questions you can't express as a "
        "precise Knowledge Graph (DQL) query."
    )
    args_schema: type[BaseModel] = _DiffbotAskInput

    def _run(
        self,
        question: str,
        run_manager: CallbackManagerForToolRun | None = None,
    ) -> str:
        messages = [{"role": "user", "content": question}]
        with self._sync_db() as db:
            answer = "".join(db.ask(messages))
        if not answer:
            raise DiffbotError(_NO_ANSWER)
        return answer

    async def _arun(
        self,
        question: str,
        run_manager: AsyncCallbackManagerForToolRun | None = None,
    ) -> str:
        messages = [{"role": "user", "content": question}]
        parts: list[str] = []
        async with self._async_db() as db:
            async for chunk in db.ask(messages):
                parts.append(chunk)
        answer = "".join(parts)
        if not answer:
            raise DiffbotError(_NO_ANSWER)
        return answer


class _DiffbotDQLProbeInput(BaseModel):
    queries: list[str] = Field(
        min_length=1,
        max_length=20,
        description=(
            "DQL query variants to probe (1-20). Each is run with size=0 "
            "(hit count only)."
        ),
    )
    workers: int = Field(
        default=8, ge=1, le=8, description="Max concurrent requests (1-8)."
    )


class DiffbotDQLProbeTool(_BaseDiffbotComponent, BaseTool):
    """Tool that probes DQL query variants in parallel, returning hit counts only.

    Each query runs with `size=0`, so the response carries the match count but no
    entity data — cheap and fast. Use it to check a query's selectivity (too
    broad? too narrow?) and compare variants before committing to a full
    `diffbot_knowledge_graph` query. A rejected variant reports its own `error`
    without discarding the other counts.
    """

    name: str = "diffbot_dql_probe"
    description: str = (
        "Probe one or more DQL query variants in parallel and get the hit count "
        "for each (size=0, no entity data). Use to validate that a query is "
        "well-shaped — not matching zero results or millions — before running it."
    )
    args_schema: type[BaseModel] = _DiffbotDQLProbeInput

    @staticmethod
    def _hit_count(query: str, body: Any) -> dict[str, Any]:
        hits = body.get("hits") if isinstance(body, dict) else None
        return {"query": query, "hits": hits}

    @staticmethod
    def _failure(query: str, exc: APIError, token: str) -> dict[str, Any]:
        return {"query": query, "hits": None, **api_error_result(exc, token)}

    def _run(
        self,
        queries: list[str],
        workers: int = 8,
        run_manager: CallbackManagerForToolRun | None = None,
    ) -> list[dict[str, Any]]:
        with self._sync_db() as db:

            def probe(query: str) -> dict[str, Any]:
                try:
                    body = db.dql(query, size=0)
                except APIError as e:
                    if is_infra_error(e):
                        raise
                    return self._failure(query, e, db.token)
                return self._hit_count(query, body)

            with ThreadPoolExecutor(max_workers=workers) as pool:
                return list(pool.map(probe, queries))

    async def _arun(
        self,
        queries: list[str],
        workers: int = 8,
        run_manager: AsyncCallbackManagerForToolRun | None = None,
    ) -> list[dict[str, Any]]:
        semaphore = asyncio.Semaphore(workers)
        async with self._async_db() as db:

            async def probe(query: str) -> dict[str, Any]:
                try:
                    async with semaphore:
                        body = await db.dql(query, size=0)
                except APIError as e:
                    if is_infra_error(e):
                        raise
                    return self._failure(query, e, db.token)
                return self._hit_count(query, body)

            return list(await asyncio.gather(*(probe(q) for q in queries)))

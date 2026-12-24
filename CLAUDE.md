# langchain-diffbot

LangChain integration package for the Diffbot APIs (Knowledge Graph, Extract, Web Search, NLP entities, Crawl, and the Diffbot LLM RAG endpoint).

## Stack

- **Build/deps**: `uv` (not Poetry/pip). `pyproject.toml` is PEP 621 with `hatchling` as the build backend. Dependency groups (`test`, `lint`, `typing`) are declared under `[dependency-groups]` and invoked via `uv run --group <name> ...`.
- **HTTP / Diffbot transport**: the official [`diffbot-python`](https://github.com/diffbot/diffbot-python) SDK. It wraps `httpx` under the hood, so `respx` continues to work for unit tests — mocks target the real upstream URLs (KG: `POST https://kg.diffbot.com/kg/v3/dql` with a JSON body, web search: `https://llm.diffbot.com/api/v1/web_search`, extract: `https://api.diffbot.com/v3/analyze`, ask: `https://llm.diffbot.com/rag/v1/chat/completions`, NLP: `https://nl.diffbot.com/v1/`, crawl: `https://api.diffbot.com/v3/crawl`, ontology: `https://kg.diffbot.com/kg/ontology`). It is published on PyPI as `diffbot` and declared as `diffbot>=3.4.0,<4`; `uv.lock` resolves it from PyPI. To pick up a new SDK release, run `uv lock --upgrade-package diffbot --no-sources` with the uv version CI pins (0.9.5, so the lock stays at `revision = 3`). `langchain-core` / `langchain-tests` also come from PyPI, locally and in release builds; there is no `[tool.uv.sources]` table.
- **Models**: `pydantic` v2.
- **LangChain**: targets `langchain-core >=1.0,<2.0`. `langchain-core` and `langchain-tests` resolve from PyPI everywhere, the same as release builds.
- **Test runner**: `pytest` with `asyncio_mode = "auto"`.

## Architectural decisions

### Thin layer over diffbot-python

Every public class calls `diffbot.Diffbot` / `diffbot.DiffbotAsync` methods directly inside a small context-managed lifecycle helper. We do **not** maintain a wrapper that mirrors every SDK method — adding a thin LangChain surface for a new SDK method should be a ~30-line change, no plumbing edits required.

Each class accepts the SDK's kwargs by name. The only renames are LangChain-convention: `size` → `k` on the KG retriever, `num_results` → `k` on the web-search retriever. Everything else (`from_`, `filter`, `format`, `exportspec`, `extra`, `max_tokens`, `api`, `fmt`, `lang`) keeps its SDK name.

### Client-only: the SDK client is the single configuration surface

`_BaseDiffbotComponent` (in `_base.py`) gives every class exactly two fields: `client` (a `diffbot.Diffbot`) and `async_client` (a `diffbot.DiffbotAsync`). The caller builds the SDK client and passes it in; `_sync_db` / `_async_db` yield it as-is and **never close it** (the caller owns the lifecycle), and raise a clear error if the matching client is missing. There is no `diffbot_api_token` / `timeout` on components and no per-call client construction — the component never builds a client itself.

This is deliberate: there is one way to give a component HTTP access (hand it a client), and one place to configure the SDK (the client you build). Everything the SDK supports — token, `timeout`, custom URLs (`analyze_url`, `web_search_url`, …), `transport=` (logging/retries/headers, or `httpx.MockTransport(...)` in tests) — is set on that client, not mirrored as component fields. Share one client across many components to reuse a single connection pool. Pick the execution mode by which client you build: `Diffbot` for the sync surface, `DiffbotAsync` for the async surface, both if a component is used both ways. Unit tests still mock at the httpx layer with `respx`, so they construct a `Diffbot(token="t")` and pass `client=`/`async_client=` without needing a real transport.

### Both sync and async are implemented natively

Every retriever/tool/loader/chat-model defines both the sync and async surface (`_get_relevant_documents`/`_aget_relevant_documents`, `_run`/`_arun`, `lazy_load`/`alazy_load`, `_stream`/`_astream`), each delegating to the matching method on `Diffbot` / `DiffbotAsync`.

LangChain would let us implement only one and inherit a thread-pool fallback for the other, but for HTTP-bound integrations that fallback caps concurrency at the default executor size (~12 workers) and breaks cancellation propagation. Native async lets a single event loop hold hundreds of in-flight Diffbot calls.

### No `_async`/`_sync` codegen split

The methods are short enough (typically one SDK call inside a context manager) that hand-mirroring is cheaper than maintaining a codegen script and a CI drift check. Revisit if any single feature area grows past ~100 lines of non-trivial async logic that needs a sync twin.

### Output shaping on the retrievers

`DiffbotKnowledgeGraphRetriever` and `DiffbotWebSearchRetriever` accept `fields` (metadata allowlist), `content_fields` (priority list for `page_content`), and `document_mapper` (full override). Diffbot KG entities and web-search results can run thousands of tokens each — without shaping, a single retrieval can blow past LLM input limits when fed into a tool call. Defaults preserve everything; agent-style users are expected to pass `fields=[...]`.

### DQL authoring tools: ontology + probe

To let an agent build valid DQL on the fly (rather than guessing field names), two tools wrap the SDK's DQL-authoring helpers:

- `DiffbotOntologyTool` — navigates the KG ontology (`Diffbot.dql_fetch_ontology()` → `diffbot.Ontology`). It fetches the ontology once over HTTP and caches the `Ontology` in memory on the tool instance (a `PrivateAttr`) for the rest of its lifetime — the caching policy is the consumer's, not the SDK's. Ops mirror the `db dql ontology` CLI: `types`/`composites`/`enums`/`taxonomies`/`fields`/`taxonomy`/`enum`/`search`.
- `DiffbotDQLProbeTool` — probes query variants with concurrent `Diffbot.dql()` calls at `size=0` (hit counts only), so an agent can check selectivity before committing. It does not use `dql_parallel()`, which loses every result when one query fails.

The intended agent loop is **introspect (ontology) → probe → run (`DiffbotKnowledgeGraphTool`) → refine**; `examples/company_research` demonstrates it end to end.

### Model-controlled input and tool errors

Tool arguments come from a model. Bound sizes in the args schema, check anything that reaches a URL path before sending (extract `api` is an allowlist), and never compile model text as a regex. Every page URL (tool and loaders) goes through `normalize_web_url`, and server error text in a tool result goes through `scrub_token`. Tools return an error dict for 4xx responses the model can fix; 401, 403, 429, 5xx and connection errors raise. Cap large tool output with a developer-set limit and a visible marker.

### Admin / utility SDK methods are not wrapped

Methods like `crawl_list_jobs`, `crawl_get_job`, `crawl_delete_job`, and `dql_refresh_ontology` don't fit cleanly as LangChain primitives. We don't wrap them, but since every component exposes `.client` / `.async_client`, users can reach them directly.

## Documentation

`README.md` is the canonical documentation: install, auth, all classes, examples. LangChain does not host Diffbot pages; it lists this package externally (table rows and a provider card that link to this repo) via `scripts/data/integration_external_docs.yaml` in `langchain-ai/docs`. Listing changes go through LangChain's Integration listing issue form (never a manual PR), filed by a human. Use the `readme-listing-check` skill to verify the README and the listing.

| File | Audience | Owns |
|------|----------|------|
| `README.md` | GitHub / PyPI readers | Complete reference |
| LangChain listing (external) | LangChain docs readers | One-line descriptions and links back to the README |

**LangChain 1.x imports in README examples:** Use `langchain.messages` for message types; use `langchain_core` for `Document`, prompts, output parsers, and runnables. Do not use `langchain.documents` or `langchain.prompts`; those modules do not exist in current `langchain` releases.

Two unit suites keep the README in lockstep with the package: `tests/unit_tests/test_readme_parity.py` (the `## Components reference` table matches `__all__`, every class is documented, every example builds a client) and `tests/unit_tests/test_readme_examples.py` (every executable example runs under `respx` mocks; the crawl example is documented but not executed — flagged via `tests/readme.py`'s `is_executable`). README blocks are not run live.

`tests/unit_tests/test_standard.py` runs the `langchain-tests` retriever conformance suite against a mocked DQL route. The only live test is `tests/integration_tests/test_live_smoke.py`: 7 API calls, one per surface, asserting non-empty results. Keep it small; never run crawls or `/v4/account` there.

## Commands

```
make format          # ruff format + ruff check --fix
make lint            # ruff check + ruff format --check
make typing          # mypy on the package
make test            # unit tests
make test_integration  # live smoke test, 7 calls (needs DIFFBOT_API_TOKEN)
```

## Continuous integration

`.github/workflows/ci.yml` runs on every push to `main` and every PR: `make lint` + `make typing` (Python 3.12) and `make test` (Python 3.10 and 3.13), plus a Python 3.10 job that runs the core unit tests against the lowest declared dependency versions (without the `test` group). `.github/workflows/integration.yml` runs `make test_integration` on push to `main`, on a twice-monthly drift schedule (1st and 15th at 14:17 UTC), and on-demand (`workflow_dispatch`), reading the repo-level `DIFFBOT_API_TOKEN` secret; the job fails if it is empty. It is kept off the per-PR path on purpose so the token is never exposed to untrusted fork PR code.

Every CI install is `uv sync --no-sources` and sets `UV_NO_SYNC=true` so the `make` targets' `uv run` reuse the synced env. pyproject.toml has no `[tool.uv.sources]` table (it was removed so Dependabot's `uv` updater can resolve the project), so `--no-sources` is now redundant but harmless; everything resolves from PyPI, the same path release builds take.

## Releasing

Releases go through PyPI trusted publishing only (`.github/workflows/release.yml`); there are no PyPI tokens and no manual publish targets. Per-version flow:

```
make bump-patch            # 0.1.0 → 0.1.1  (or bump-minor / bump-major)
# merge the bump, then push the matching tag, e.g. v0.1.1
make verify-release        # install from PyPI in a throwaway venv
```

The tag must match the `pyproject.toml` version. The workflow runs lint, typing and unit tests before building. PyPI never allows re-uploading a version. Actions in `release.yml` are pinned to commit SHAs (Dependabot updates them).

## Layout

```
langchain_diffbot/
├── __init__.py            # public re-exports — every user-facing class listed in __all__
├── _base.py               # _BaseDiffbotComponent — holds client / async_client; yields them per call (never closes)
├── _logging.py            # private: httpx log filter that redacts the token (installed by _base.py)
├── _utils.py              # private: extract input checks and body helper, error mapping, truncation
├── chat_models.py         # ChatDiffbot (wraps `ask`)
├── document_loaders.py    # DiffbotExtractLoader, DiffbotCrawlLoader
├── retrievers.py          # DiffbotKnowledgeGraphRetriever, DiffbotWebSearchRetriever
├── tools.py               # DiffbotExtractTool, DiffbotWebSearchTool, DiffbotEntitiesTool, DiffbotKnowledgeGraphTool, DiffbotAskTool, DiffbotOntologyTool, DiffbotDQLProbeTool
└── py.typed               # PEP 561 marker
tests/
├── unit_tests/            # no network — use respx to mock the SDK's httpx calls
└── integration_tests/     # hit real Diffbot; require DIFFBOT_API_TOKEN
```

New public surfaces go in their own top-level module and get re-exported from `__init__.py`. `tests/unit_tests/test_imports.py` asserts the public surface.

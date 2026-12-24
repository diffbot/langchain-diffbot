# Changelog

## Unreleased

Hardening release. Some input that used to be accepted is now rejected, and some tool output is now capped.

### Fixed

- Extract returned an empty body with the default `fmt="markdown"`. The tool, loader and downloaded crawl records now read `content`, then `text`, then `markdown`.
- `DiffbotKnowledgeGraphTool` and `DiffbotExtractTool` return `{"error", "statusCode"}` for 4xx responses other than 401, 403 and 429 instead of raising.
- `DiffbotDQLProbeTool` reports a per-query `error` instead of losing every count when one query fails.
- `DiffbotAskTool` and `ChatDiffbot` raise `diffbot.errors.DiffbotError` when the stream has no text, instead of returning an empty answer.
- `ChatDiffbot` applies `stop`, and sends the text of list-style content instead of its Python `repr`.
- Retrievers and the web search tool no longer crash on `"data": null` / `"search_results": null`.
- DQL examples use `categories.name` (`industries` is not in the KG ontology).

### Security

- The model can no longer choose an arbitrary extract API path or query string.
- URLs pointing at private, loopback, link-local, reserved or cloud-metadata hosts are refused, including shorthand IPv4 (`127.1`, `2130706433`, `0x7f000001`) and IPv4-mapped IPv6. DNS names are not resolved.
- Tool error dicts redact the token, and any `token=` value, echoed in an API error body.
- Ontology `search` values are matched as plain text, so a model-supplied regex cannot hang the process.
- `extract_options` and `crawl_kwargs` are hidden from `repr` and traces.
- Importing the package adds a filter to the `httpx` logger that redacts the `token` query parameter (`token=REDACTED`) in request logs.

### Now rejected (previously accepted)

- Extract tool: an `api` outside the built-in extract APIs (add your own with `custom_apis`), and URLs that are empty, not `http(s)`, carry credentials, or name a non-public host (including single-label and `.local` / `.internal` names).
- Extract loader and crawl loader: the same URL rules apply to `urls` and `site`. A refused extract URL follows `on_error`; a refused `site` fails at construction. `site` is one URL.
- Extract loader: `api` values that are paths, contain query syntax, or are `crawl`, `bulk` or `account`.
- `extract_options` containing `url`, `api` or `fmt`.
- DQL tool: `size` outside 1-100 and negative `from_`. Web search tool: `num_results` outside 1-100 and `max_tokens` below 1. Probe: `queries` outside 1-20 items and `workers` outside 1-8 (`workers=0` used to hang).
- Retriever: any `format` other than `json`. `format` and `exportspec` are deprecated.
- Crawl loader: `job_name` without `download=True`, and `poll_interval` of 0 or less.
- `ChatDiffbot`: non-text content parts.

### New output caps and options

- Extract tool `content`: 20,000 characters (`max_content_chars`).
- Web search tool `content` / `snippet`: 5,000 characters per result (`max_content_chars`).
- Ontology tool lists: 300 items (`max_items`).
- DQL tool: optional `fields` allowlist (default: everything).
- Extract loader: `on_error="skip"` (default `"raise"`).
- Crawl loader: unique default job names.

Set a cap to `None` to disable it.

### Internal

- The live suite is one 7-call smoke test; the retriever conformance suite runs offline. CI tests the lowest declared dependencies.
- Releases are trusted publishing only; the manual publish targets are removed.
- Removed the pre-publish `make dev-sdk` target and the SDK relock TODOs now that `diffbot` 3.4.0 is on PyPI.

## 0.3.0 - 2026-11-17

Require `diffbot>=3.4.0,<4`. 0.2.0 is already on PyPI, so this release is 0.3.0.

DQL follows the SDK: POST `https://kg.diffbot.com/kg/v3/dql` with a JSON body; the token stays the `token` query parameter. GET remains the low-level escape hatch.

`uv.lock` resolves `diffbot` 3.4.0 from PyPI (`uv lock --no-sources`).

Publishing is PyPI trusted publishing from `.github/workflows/release.yml` (no token, no GitHub environment). Tag `v0.3.0`. The SDK still has no `py.typed` marker, so the mypy override stays.

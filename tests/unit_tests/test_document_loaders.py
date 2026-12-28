"""Unit tests for the Diffbot document loaders (no network)."""

from __future__ import annotations

import httpx
import pytest
import respx
from diffbot import Diffbot, DiffbotAsync
from diffbot.crawl import CrawlEvent, CrawlEventType
from diffbot.errors import APIError, JobError
from langchain_core.documents import Document

from langchain_diffbot import DiffbotCrawlLoader, DiffbotExtractLoader

ANALYZE_URL = "https://api.diffbot.com/v3/analyze"


@respx.mock
def test_extract_loader_yields_one_document_per_url() -> None:
    respx.get(ANALYZE_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "objects": [
                    {
                        "text": "Hello",
                        "title": "Ex",
                        "type": "article",
                        "pageUrl": "https://example.com",
                    }
                ]
            },
        )
    )
    loader = DiffbotExtractLoader(
        client=Diffbot(token="t"),
        urls=["https://example.com", "https://example.com/2"],
    )
    docs = list(loader.lazy_load())
    assert len(docs) == 2
    assert docs[0].page_content == "Hello"
    assert docs[0].metadata["url"] == "https://example.com"
    assert docs[1].metadata["url"] == "https://example.com/2"


@respx.mock
async def test_extract_loader_alazy_load() -> None:
    respx.get(ANALYZE_URL).mock(
        return_value=httpx.Response(
            200, json={"objects": [{"text": "x", "title": "t"}]}
        )
    )
    loader = DiffbotExtractLoader(
        async_client=DiffbotAsync(token="t"), urls=["https://example.com"]
    )
    docs = [d async for d in loader.alazy_load()]
    assert len(docs) == 1
    assert docs[0].page_content == "x"


def test_crawl_loader_default_mapper_filters_to_url_events() -> None:
    # Bypass the SDK by stubbing `_kwargs` and feeding events through the mapper
    # directly — the crawl SDK path is integration-tested upstream.
    loader = DiffbotCrawlLoader(client=Diffbot(token="t"), site="https://example.com")
    job_event = CrawlEvent(
        event_type=CrawlEventType.JOB_CREATED,
        timestamp="now",
        details={"job_name": "j1"},
    )
    url_event = CrawlEvent(
        event_type=CrawlEventType.URL_PROCESSED,
        timestamp="2026-01-01T00:00:00",
        details={"url": "https://example.com/page", "status": "ok"},
    )
    assert loader._map_event(job_event) is None
    doc = loader._map_event(url_event)
    assert doc is not None
    assert doc.page_content == "https://example.com/page"
    assert doc.metadata == {
        "url": "https://example.com/page",
        "status": "ok",
        "crawl_timestamp": "2026-01-01T00:00:00",
    }


def test_crawl_loader_custom_event_mapper() -> None:
    def mapper(event: CrawlEvent):
        # Pass-through both event types as a single-string Document.
        from langchain_core.documents import Document

        return Document(
            page_content=event.event_type.value,
            metadata=dict(event.details),
        )

    loader = DiffbotCrawlLoader(
        client=Diffbot(token="t"), site="https://example.com", event_mapper=mapper
    )
    job_event = CrawlEvent(
        event_type=CrawlEventType.JOB_CREATED,
        timestamp="now",
        details={"job_name": "j1"},
    )
    doc = loader._map_event(job_event)
    assert doc is not None
    assert doc.page_content == "job_created"
    assert doc.metadata == {"job_name": "j1"}


def test_crawl_loader_defaults_watch_true() -> None:
    loader = DiffbotCrawlLoader(client=Diffbot(token="t"), site="https://example.com")
    kwargs = loader._kwargs()
    assert kwargs.pop("job_name").startswith("lc-")
    assert kwargs == {"watch": True}


def test_crawl_loader_user_can_override_watch() -> None:
    loader = DiffbotCrawlLoader(
        client=Diffbot(token="t"),
        site="https://example.com",
        crawl_kwargs={"watch": False, "hops": 3, "job_name": "mine"},
    )
    assert loader._kwargs() == {"watch": False, "hops": 3, "job_name": "mine"}


@respx.mock
def test_extract_loader_passes_extract_options() -> None:
    route = respx.get(ANALYZE_URL).mock(
        return_value=httpx.Response(200, json={"objects": [{"text": "x"}]})
    )
    loader = DiffbotExtractLoader(
        client=Diffbot(token="t"),
        urls=["https://example.com"],
        extract_options={"timeout": 5000, "fields": ["links", "meta"], "paging": False},
    )
    assert len(list(loader.lazy_load())) == 1
    params = route.calls.last.request.url.params
    assert params["timeout"] == "5000"
    assert params["fields"] == "links,meta"


@respx.mock
async def test_extract_loader_alazy_load_passes_extract_options() -> None:
    route = respx.get(ANALYZE_URL).mock(
        return_value=httpx.Response(200, json={"objects": [{"text": "x"}]})
    )
    loader = DiffbotExtractLoader(
        async_client=DiffbotAsync(token="t"),
        urls=["https://example.com"],
        extract_options={"timeout": 7000, "mode": "article"},
    )
    assert len([d async for d in loader.alazy_load()]) == 1
    params = route.calls.last.request.url.params
    assert params["timeout"] == "7000"
    assert params["mode"] == "article"


@respx.mock
def test_extract_loader_default_sends_no_extra_options() -> None:
    route = respx.get(ANALYZE_URL).mock(
        return_value=httpx.Response(200, json={"objects": [{"text": "x"}]})
    )
    loader = DiffbotExtractLoader(client=Diffbot(token="t"), urls=["https://e.com"])
    list(loader.lazy_load())
    assert "fields" not in route.calls.last.request.url.params


def _crawl_stubs(mocker, statuses: list[dict], records: list[dict]):  # type: ignore[no-untyped-def]
    db = Diffbot(token="t")
    started = mocker.patch.object(
        db,
        "crawl",
        return_value=iter(
            [CrawlEvent(CrawlEventType.JOB_CREATED, "now", {"job_name": "job1"})]
        ),
    )
    get_job = mocker.patch.object(db, "crawl_get_job", side_effect=statuses)
    download = mocker.patch.object(db, "crawl_download", return_value=records)
    return db, started, get_job, download


_RECORDS = [
    {"text": "Page one", "title": "One", "pageUrl": "https://example.com/1"},
    {"text": "Page two", "title": "Two", "pageUrl": "https://example.com/2"},
]


def test_crawl_loader_download_starts_polls_and_downloads(mocker) -> None:  # type: ignore[no-untyped-def]
    db, started, get_job, download = _crawl_stubs(
        mocker,
        [{"jobStatus": {"status": 0}}, {"jobStatus": {"status": 9, "message": "done"}}],
        _RECORDS,
    )
    loader = DiffbotCrawlLoader(
        client=db,
        site="https://example.com",
        download=True,
        poll_interval=0.001,
        download_num=5,
        crawl_kwargs={"hops": 1},
    )
    docs = list(loader.lazy_load())
    started.assert_called_once_with(
        "https://example.com", hops=1, watch=False, job_name=mocker.ANY
    )
    assert get_job.call_count == 2
    download.assert_called_once_with("job1", format="json", type=None, num=5)
    assert [d.page_content for d in docs] == ["Page one", "Page two"]
    assert docs[0].metadata["url"] == "https://example.com/1"
    assert docs[0].metadata["title"] == "One"


def test_crawl_loader_download_reuses_existing_job(mocker) -> None:  # type: ignore[no-untyped-def]
    db, started, _, download = _crawl_stubs(
        mocker, [{"jobStatus": {"status": 9, "message": "done"}}], _RECORDS
    )
    loader = DiffbotCrawlLoader(
        client=db, site="https://example.com", download=True, job_name="existing"
    )
    assert len(list(loader.lazy_load())) == 2
    started.assert_not_called()
    assert download.call_args.args == ("existing",)


def test_crawl_loader_download_raises_on_failed_job(mocker) -> None:  # type: ignore[no-untyped-def]
    db, *_ = _crawl_stubs(
        mocker, [{"jobStatus": {"status": 4, "message": "Job failed"}}], []
    )
    loader = DiffbotCrawlLoader(client=db, site="https://example.com", download=True)
    with pytest.raises(JobError):
        list(loader.lazy_load())


def test_crawl_loader_download_times_out(mocker) -> None:  # type: ignore[no-untyped-def]
    db, *_ = _crawl_stubs(mocker, [{"jobStatus": {"status": 0}}] * 50, [])
    loader = DiffbotCrawlLoader(
        client=db,
        site="https://example.com",
        download=True,
        poll_interval=0.001,
        poll_timeout=0,
    )
    with pytest.raises(TimeoutError):
        list(loader.lazy_load())


async def test_crawl_loader_download_async(mocker) -> None:  # type: ignore[no-untyped-def]
    db = DiffbotAsync(token="t")

    async def fake_crawl(site, **kwargs):  # type: ignore[no-untyped-def]
        assert kwargs["watch"] is False
        yield CrawlEvent(CrawlEventType.JOB_CREATED, "now", {"job_name": "job1"})

    mocker.patch.object(db, "crawl", fake_crawl)
    mocker.patch.object(
        db,
        "crawl_get_job",
        side_effect=[{"jobStatus": {"status": 0}}, {"jobStatus": {"status": 9}}],
    )
    mocker.patch.object(db, "crawl_download", return_value=_RECORDS)
    loader = DiffbotCrawlLoader(
        async_client=db, site="https://example.com", download=True, poll_interval=0.001
    )
    docs = [d async for d in loader.alazy_load()]
    assert [d.page_content for d in docs] == ["Page one", "Page two"]


def test_crawl_loader_default_path_does_not_download(mocker) -> None:  # type: ignore[no-untyped-def]
    db = Diffbot(token="t")
    crawl = mocker.patch.object(db, "crawl", return_value=iter([]))
    download = mocker.patch.object(db, "crawl_download")
    assert list(DiffbotCrawlLoader(client=db, site="https://e.com").lazy_load()) == []
    crawl.assert_called_once_with("https://e.com", watch=True, job_name=mocker.ANY)
    download.assert_not_called()


def test_crawl_loader_download_raises_on_missing_job(mocker) -> None:  # type: ignore[no-untyped-def]
    # crawl_get_job returns {} for an unknown job; don't poll it until timeout.
    db, _, get_job, download = _crawl_stubs(mocker, [{}], [])
    loader = DiffbotCrawlLoader(
        client=db, site="https://example.com", download=True, job_name="typo"
    )
    with pytest.raises(JobError, match="not found"):
        list(loader.lazy_load())
    assert get_job.call_count == 1
    download.assert_not_called()


def test_crawl_loader_rejects_urls_download_type() -> None:
    # The `urls` report is CSV text; iterating it as records would be garbage.
    with pytest.raises(ValueError, match="urls"):
        DiffbotCrawlLoader(
            client=Diffbot(token="t"),
            site="https://example.com",
            download=True,
            download_type="urls",
        )


def test_crawl_loader_record_mapper_can_skip(mocker) -> None:  # type: ignore[no-untyped-def]
    db, *_ = _crawl_stubs(
        mocker, [{"jobStatus": {"status": 9, "message": "done"}}], _RECORDS
    )
    loader = DiffbotCrawlLoader(
        client=db,
        site="https://example.com",
        download=True,
        record_mapper=lambda r: (
            None if r["title"] == "One" else Document(page_content=r["text"])
        ),
    )
    assert [d.page_content for d in loader.lazy_load()] == ["Page two"]


_CONTENT_BODY = {"objects": [{"content": "# Markdown body", "title": "T"}]}


@respx.mock
def test_extract_loader_reads_content_field() -> None:
    respx.get(ANALYZE_URL).mock(return_value=httpx.Response(200, json=_CONTENT_BODY))
    loader = DiffbotExtractLoader(client=Diffbot(token="t"), urls=["https://e.com"])
    assert [d.page_content for d in loader.lazy_load()] == ["# Markdown body"]


@respx.mock
async def test_extract_loader_reads_content_field_async() -> None:
    respx.get(ANALYZE_URL).mock(return_value=httpx.Response(200, json=_CONTENT_BODY))
    loader = DiffbotExtractLoader(
        async_client=DiffbotAsync(token="t"), urls=["https://e.com"]
    )
    assert [d.page_content async for d in loader.alazy_load()] == ["# Markdown body"]


def test_crawl_loader_download_reads_content_field(mocker) -> None:  # type: ignore[no-untyped-def]
    records = [{"content": "# Page", "pageUrl": "https://example.com/1"}]
    db, *_ = _crawl_stubs(mocker, [{"jobStatus": {"status": 9}}], records)
    loader = DiffbotCrawlLoader(client=db, site="https://example.com", download=True)
    assert [d.page_content for d in loader.lazy_load()] == ["# Page"]


def _one_bad_url(failure: httpx.Response | Exception):  # type: ignore[no-untyped-def]
    def handler(request: httpx.Request) -> httpx.Response:
        if "bad" not in request.url.params["url"]:
            return httpx.Response(200, json=_CONTENT_BODY)
        if isinstance(failure, Exception):
            raise failure
        return failure

    return handler


_URLS = ["https://bad.example/p?secret=1", "https://good.example"]


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(200, json={"errorCode": 500, "error": "could not fetch"}),
        httpx.Response(400, json={"error": "bad url"}),
        httpx.ReadTimeout("slow"),
    ],
    ids=["extraction-error", "http-400", "timeout"],
)
@respx.mock
def test_extract_loader_on_error_skip(
    failure: httpx.Response | Exception, caplog: pytest.LogCaptureFixture
) -> None:
    respx.get(ANALYZE_URL).mock(side_effect=_one_bad_url(failure))
    loader = DiffbotExtractLoader(
        client=Diffbot(token="t", retry=False), urls=_URLS, on_error="skip"
    )
    docs = list(loader.lazy_load())
    assert [d.metadata["url"] for d in docs] == ["https://good.example"]
    logged = [r.getMessage() for r in caplog.records if r.name.startswith("langchain")]
    assert any("https://bad.example/p" in m for m in logged)
    assert not any("secret" in m for m in logged)


@respx.mock
async def test_extract_loader_on_error_skip_async() -> None:
    respx.get(ANALYZE_URL).mock(
        side_effect=_one_bad_url(httpx.Response(400, json={"error": "bad url"}))
    )
    loader = DiffbotExtractLoader(
        async_client=DiffbotAsync(token="t"), urls=_URLS, on_error="skip"
    )
    assert len([d async for d in loader.alazy_load()]) == 1


@respx.mock
def test_extract_loader_raises_by_default() -> None:
    respx.get(ANALYZE_URL).mock(
        side_effect=_one_bad_url(httpx.Response(400, json={"error": "bad url"}))
    )
    loader = DiffbotExtractLoader(client=Diffbot(token="t"), urls=_URLS)
    with pytest.raises(APIError):
        list(loader.lazy_load())


@respx.mock
def test_extract_loader_skip_still_raises_auth_error() -> None:
    respx.get(ANALYZE_URL).mock(return_value=httpx.Response(401, json={}))
    loader = DiffbotExtractLoader(
        client=Diffbot(token="t"), urls=_URLS, on_error="skip"
    )
    with pytest.raises(APIError):
        list(loader.lazy_load())


@pytest.mark.parametrize("api", ["../v4/account", "crawl", "Bulk", "account", "a?b=1"])
def test_extract_loader_rejects_unsafe_api(api: str) -> None:
    with pytest.raises(ValueError, match="not an allowed"):
        DiffbotExtractLoader(client=Diffbot(token="t"), urls=[], api=api)


@pytest.mark.parametrize("key", ["url", "api", "fmt"])
def test_extract_loader_rejects_reserved_options(key: str) -> None:
    with pytest.raises(ValueError, match="extract_options may not set"):
        DiffbotExtractLoader(
            client=Diffbot(token="t"), urls=[], extract_options={key: "x"}
        )


def test_loader_reprs_hide_options() -> None:
    db = Diffbot(token="secret-token")
    loaders = [
        DiffbotExtractLoader(
            client=db, urls=[], extract_options={"extra": {"proxyAuth": "u:hunter2"}}
        ),
        DiffbotCrawlLoader(
            client=db,
            site="https://e.com",
            crawl_kwargs={"custom_headers": "Authorization: hunter2"},
        ),
    ]
    for loader in loaders:
        assert "hunter2" not in repr(loader)
        assert "secret-token" not in repr(loader)


def test_crawl_loader_job_name_requires_download() -> None:
    with pytest.raises(ValueError, match="download=True"):
        DiffbotCrawlLoader(
            client=Diffbot(token="t"), site="https://e.com", job_name="existing"
        )


def test_crawl_loader_rejects_zero_poll_interval() -> None:
    with pytest.raises(ValueError, match="greater than 0"):
        DiffbotCrawlLoader(
            client=Diffbot(token="t"), site="https://e.com", poll_interval=0
        )


def test_crawl_loader_job_names_are_unique_and_short() -> None:
    loader = DiffbotCrawlLoader(client=Diffbot(token="t"), site="https://e.com")
    names = {loader._kwargs()["job_name"] for _ in range(50)}
    assert len(names) == 50
    assert all(len(n) <= 30 for n in names)


_PRIVATE_URLS = [
    "http://127.1",
    "http://2130706433",
    "http://[::ffff:127.0.0.1]",
    "169.254.169.254/latest",
    "http://user:pw@example.com",
    "file:///etc/passwd",
]


@pytest.mark.parametrize("url", _PRIVATE_URLS)
@respx.mock(assert_all_called=False)
async def test_extract_loader_refuses_url_without_a_request(
    url: str, respx_mock: respx.MockRouter
) -> None:
    route = respx_mock.route().mock(return_value=httpx.Response(200, json={}))
    loader = DiffbotExtractLoader(
        client=Diffbot(token="t"), async_client=DiffbotAsync(token="t"), urls=[url]
    )
    with pytest.raises(ValueError, match="public http"):
        list(loader.lazy_load())
    with pytest.raises(ValueError, match="public http"):
        [d async for d in loader.alazy_load()]
    assert route.call_count == 0


@respx.mock
async def test_extract_loader_skips_refused_urls(
    caplog: pytest.LogCaptureFixture,
) -> None:
    route = respx.get(ANALYZE_URL).mock(
        return_value=httpx.Response(200, json=_CONTENT_BODY)
    )
    loader = DiffbotExtractLoader(
        client=Diffbot(token="t"),
        async_client=DiffbotAsync(token="t"),
        urls=["http://user:hunter2@10.0.0.1/?k=secret", "example.com"],
        on_error="skip",
    )
    for docs in (list(loader.lazy_load()), [d async for d in loader.alazy_load()]):
        # Metadata keeps the URL as given; the normalized one is sent.
        assert [d.metadata["url"] for d in docs] == ["example.com"]
    assert route.call_count == 2
    assert route.calls.last.request.url.params["url"] == "https://example.com"
    assert "http://10.0.0.1/" in caplog.text
    assert "hunter2" not in caplog.text
    assert "secret" not in caplog.text


@pytest.mark.parametrize("site", [*_PRIVATE_URLS, "https://a.com https://b.com"])
def test_crawl_loader_refuses_site(site: str) -> None:
    with pytest.raises(ValueError, match="public http"):
        DiffbotCrawlLoader(client=Diffbot(token="t"), site=site)


def test_crawl_loader_normalizes_bare_domain() -> None:
    loader = DiffbotCrawlLoader(client=Diffbot(token="t"), site="example.com")
    assert loader.site == "https://example.com"

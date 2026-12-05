"""Fixture coverage at both Skill command entry points."""

from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

import last30days
from lib import env, http


TITA_SCRIPTS = Path(__file__).resolve().parents[1] / "skills/tita/scripts"
SUBJECT = "Northwind"
WINDOW_START = "2026-10-31"
WINDOW_END = "2026-11-30"
TAVILY_URL = "https://api.tavily.com/search"
ARTICLE_URL = "https://harbor.example/ferry"
OTHER_URL = "https://quay.example/ferry"
QUERY = "Northwind ferry: ¿qué dicen?"
QUOTE = "Northwind must keep the late ferry for shift workers."
ARTICLE = f'Northwind ferry riders spoke out. Lina Pérez said, "{QUOTE}"'


@pytest.fixture
def run_skill(monkeypatch, tmp_path):
    monkeypatch.setenv("LAST30DAYS_DEFAULT_SEARCH", "grounding")
    monkeypatch.setenv("LAST30DAYS_ENGINE", "python")
    monkeypatch.setenv("FROM_BROWSER", "off")
    monkeypatch.setenv("EXCLUDE_SOURCES", "reddit")
    monkeypatch.syspath_prepend(str(TITA_SCRIPTS))

    def run(skill, *args):
        if skill == "last30days":
            monkeypatch.setattr(sys, "argv", [
                "last30days.py", SUBJECT, "--as-of", WINDOW_END, "--quick",
                "--save-dir", "", "--research-only", "--no-research-persistence",
                "--emit=json", "--json-profile=raw",
                "--x-handle", "northwind", *args,
            ])
            return last30days.main()
        import tita

        return tita.main([SUBJECT, "--as-of", WINDOW_END, "--save-dir", str(tmp_path), *args])

    return run


def test_last30days_selects_tavily_with_bounded_recent_search(run_skill, monkeypatch, capsys):
    env.CONFIG_FILE.write_text("TAVILY_API_KEY=dummy-tavily\n", encoding="utf-8")
    monkeypatch.setenv("BRAVE_API_KEY", "dummy-brave")
    calls = []

    def replay(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return {"results": [
            {"url": ARTICLE_URL, "title": "Northwind ferry riders speak out", "content": ARTICLE,
             "published_date": "Mon, 30 Nov 2026 17:00:00 GMT"},
            {"url": OTHER_URL, "title": "Northwind ferry route", "content": "Northwind ferry route details."},
            {"url": "https://harbor.example/old", "title": "Northwind's old ferry plan",
             "content": "A superseded ferry schedule", "published_date": "Fri, 30 Oct 2026 17:00:00 GMT"},
            {"url": "https://harbor.example/future", "title": "Northwind's future ferry plan",
             "published_date": "2026-12-01", "content": "A ferry schedule announced later"},
            {"url": ["invalid"], "title": "Malformed link", "published_date": {"day": 20}},
            None,
        ]}

    monkeypatch.setattr(http, "request", replay)
    plan = {"intent": "opinion", "freshness_mode": "strict_recent", "cluster_mode": "none",
            "subqueries": [{"label": "primary", "search_query": QUERY, "ranking_query": QUERY,
                            "sources": ["grounding"]}]}
    assert run_skill("last30days", "--web-backend=tavily", "--plan", json.dumps(plan)) == 0
    result = json.loads(capsys.readouterr().out)
    assert calls
    for method, url, request in calls:
        assert (method, url) == ("POST", TAVILY_URL)
        assert request["headers"]["Authorization"] == "Bearer dummy-tavily"
        body = request["json_data"]
        assert body["query"] == QUERY
        assert body["search_depth"] == "basic"
        assert body["auto_parameters"] is False
        assert body["include_answer"] is False
        assert body["include_published_date"] is True
        assert (body["start_date"], body["end_date"]) == (WINDOW_START, WINDOW_END)
        assert 1 <= body["max_results"] <= 10
    assert result["source_status"]["grounding"]["state"] == "ok"
    items = {item["url"]: item for item in result["items_by_source"]["grounding"]}
    assert set(items) == {ARTICLE_URL, OTHER_URL}
    assert items[ARTICLE_URL]["snippet"] == ARTICLE
    assert items[ARTICLE_URL]["metadata"]["tavily_date"] == WINDOW_END
    assert items[ARTICLE_URL].get("published_at") is None


def test_tita_reviews_partial_snippets_and_archives_only_verified_publication(
    run_skill, tmp_path, monkeypatch, capsys,
):
    monkeypatch.setenv("TAVILY_API_KEY", "dummy-tavily")
    changed_url = "https://harbor.example/changed-excerpt"
    stale_url = "https://harbor.example/updated-old-article"
    malformed_url = "https://harbor.example/malformed-row"
    urls = [ARTICLE_URL, OTHER_URL, changed_url, stale_url]
    results = [
        {"url": url, "title": "Northwind ferry riders speak out", "content": ARTICLE}
        for url in urls
    ]
    for row in results:
        if row["url"] != OTHER_URL:
            row["published_date"] = "2026-11-29"
    results.extend([
        {"url": malformed_url, "content": {"text": ARTICLE}},
        {"url": "https://harbor.example/known-outside", "title": SUBJECT, "content": ARTICLE,
         "published_date": "2026-10-30"},
    ])
    pages = {
        ARTICLE_URL: ('<meta property="article:published_time" content="2026-11-28T12:30:00Z">'
                      f'<meta name="author" content="Jo Park"><p>{ARTICLE}</p>'),
        OTHER_URL: f'<meta property="article:modified_time" content="2026-11-28"><p>{ARTICLE}</p>',
        changed_url: ('<meta property="article:published_time" content="2026-11-28">'
                      '<p>Northwind ferry riders did not comment.</p>'),
        stale_url: f'<meta property="article:published_time" content="2026-10-01"><p>{ARTICLE}</p>',
    }

    def replay(method, url, **kwargs):
        if method == "POST" and url == TAVILY_URL:
            return {"results": results}
        if method == "GET" and url in pages:
            assert kwargs["public_only"] is True
            return (pages[url], SimpleNamespace(url=url)) if kwargs.get("return_headers") else pages[url]
        pytest.fail(f"Unexpected request {method} {url}")

    monkeypatch.setattr(http, "request", replay)
    assert run_skill("tita", "--web-backend=tavily", "--prepare-review") == 0
    capture = Path(capsys.readouterr().out.strip())
    staged = json.loads(capture.read_text())
    try:
        rows = staged["candidates"]
        assert {row["source_url"] for row in rows} == {ARTICLE_URL, OTHER_URL, changed_url}
        quotes = {row["source_url"]: row for row in rows if row["contribution_type"] == "reported_quote"}
        assert all(row["partial"] and row["original_text"] == QUOTE for row in quotes.values())
        assert quotes[OTHER_URL]["published_at"] is None
        assert quotes[changed_url]["published_at"] is None
        assert quotes[ARTICLE_URL]["published_at"].startswith("2026-11-28")
        assert quotes[ARTICLE_URL]["author"] == "Lina Pérez"
        assert quotes[ARTICLE_URL]["metadata"]["article_author"] == "Jo Park"
        assert staged["proposed"][quotes[ARTICLE_URL]["id"]] == "current"

        import tita_review

        decisions = tmp_path / "decisions.json"
        decisions.write_text("{}", encoding="utf-8")
        assert tita_review.main([str(capture), str(decisions)]) == 0
        brief_path, archive_path = map(Path, capsys.readouterr().out.strip().splitlines())
        brief = brief_path.read_text()
        assert "Tavily Search." in brief
        assert "Some relevant records lacked a verifiable publication date." in brief
        published = [json.loads(line) for line in archive_path.read_text().splitlines()]
        assert {row["source_url"] for row in published} == {ARTICLE_URL}
        assert any(row["original_text"] == QUOTE for row in published)
    finally:
        capture.unlink(missing_ok=True)


def test_tita_uses_the_public_landing_page_and_quote_introduction(
    run_skill, tmp_path, monkeypatch, capsys,
):
    monkeypatch.setenv("TAVILY_API_KEY", "dummy-tavily")
    landing = "https://publisher.example/archive/ferry"
    snippet = f'Lina Pérez said, "{QUOTE}"'
    passage = f"In 2019, Northwind spokesperson {snippet}"

    def replay(method, url, **kwargs):
        if (method, url) == ("POST", TAVILY_URL):
            return {"results": [{"url": ARTICLE_URL, "title": "Northwind ferry", "content": snippet,
                                 "published_date": WINDOW_END}]}
        assert (method, url) == ("GET", ARTICLE_URL)
        assert kwargs["public_only"] is True
        page = (f'<meta property="article:published_time" content="{WINDOW_END}">'
                f'<meta name="author" content="Jo Park"><p>{passage}</p>')
        return (page, SimpleNamespace(url=landing)) if kwargs.get("return_headers") else page

    monkeypatch.setattr(http, "request", replay)
    assert run_skill("tita", "--web-backend=tavily", "--prepare-review") == 0
    capture = Path(capsys.readouterr().out.strip())
    try:
        staged = json.loads(capture.read_text())
        quote = next(row for row in staged["candidates"] if row["contribution_type"] == "reported_quote")
        parent = next(row for row in staged["candidates"] if row["id"] == quote["parent_id"])
        assert parent["original_text"] == passage
        assert quote["original_text"] == QUOTE
        assert quote["source_url"] == parent["source_url"] == landing
        assert quote["metadata"]["publisher"] == "publisher.example"
        assert quote["metadata"]["quoted_year"] == 2019
        assert staged["proposed"][quote["id"]] == "context"

        import tita_review

        decisions = tmp_path / "decisions.json"
        decisions.write_text("{}", encoding="utf-8")
        assert tita_review.main([str(capture), str(decisions)]) == 0
        brief_path, archive_path = map(Path, capsys.readouterr().out.strip().splitlines())
        published = [json.loads(line) for line in archive_path.read_text().splitlines()]
        archived = next(row for row in published if row["id"] == quote["id"])
        assert archived["metadata"]["attribution"]["role"] == "spokesperson"
        assert archived["metadata"]["subject_voice"] is True
        brief = brief_path.read_text()
        assert "Current attributable outside speakers: 0." in brief
        context = brief.split("## Subject context", 1)[1].split("## Source coverage", 1)[0]
        assert "2019 · " in context
    finally:
        capture.unlink(missing_ok=True)


@pytest.mark.parametrize("skill", ["last30days", "tita"])
def test_explicit_tavily_reports_missing_credential_without_search(skill, run_skill, monkeypatch, capsys):
    monkeypatch.setenv("BRAVE_API_KEY", "dummy-brave")
    monkeypatch.setattr(http, "request", lambda *a, **kw: pytest.fail("Unexpected network request"))
    with pytest.raises(SystemExit) as exc:
        run_skill(skill, "--web-backend=tavily")
    assert exc.value.code == 2
    assert "TAVILY_API_KEY is required" in capsys.readouterr().err


@pytest.mark.parametrize("skill", ["last30days", "tita"])
@pytest.mark.parametrize("failure,state", [
    (401, "auth-failed"),
    (429, "rate-limited"),
    ("timeout", "timeout"),
    ("malformed", "schema-drift"),
])
def test_explicit_tavily_surfaces_provider_failure(skill, failure, state, run_skill, monkeypatch, capsys):
    monkeypatch.setenv("TAVILY_API_KEY", "dummy-tavily")
    monkeypatch.setenv("BRAVE_API_KEY", "dummy-brave")

    def replay(method, url, **kwargs):
        assert (method, url) == ("POST", TAVILY_URL)
        if failure == "timeout":
            raise http.DeadlineExceeded(dispatched=True)
        if failure == "malformed":
            return {"results": {"error": "unexpected payload"}}
        raise http.HTTPError(f"HTTP {failure}", status_code=failure)

    monkeypatch.setattr(http, "request", replay)
    args = ["--prepare-review"] if skill == "tita" else []
    assert run_skill(skill, "--web-backend=tavily", *args) == 0
    output = capsys.readouterr().out.strip()
    if skill == "tita":
        capture = Path(output)
        try:
            status = json.loads(capture.read_text())["source_status"]["grounding"]
        finally:
            capture.unlink(missing_ok=True)
    else:
        status = json.loads(output)["source_status"]["grounding"]
    assert status["state"] == state and status["attempted"]
    assert "Tavily Search" in status["detail"]


def test_last30days_resolution_uses_explicit_tavily_and_research_dates(run_skill, monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "dummy-tavily")
    monkeypatch.setenv("BRAVE_API_KEY", "dummy-brave")
    queries = []

    def replay(method, url, **kwargs):
        assert (method, url) == ("POST", TAVILY_URL)
        body = kwargs["json_data"]
        assert (body["start_date"], body["end_date"]) == (WINDOW_START, WINDOW_END)
        queries.append(body["query"])
        return {"results": []}

    monkeypatch.setattr(http, "request", replay)
    assert run_skill("last30days", "--auto-resolve", "--web-backend=tavily") == 0
    assert f"{SUBJECT} subreddit reddit" in queries
    assert f"{SUBJECT} X twitter handle" in queries


@pytest.mark.parametrize("failure,state", [
    (401, "auth-failed"),
    (429, "rate-limited"),
    ("timeout", "timeout"),
])
def test_host_plan_keeps_pinned_resolution_failures_when_grounding_returns_evidence(
    failure, state, run_skill, monkeypatch, capsys,
):
    monkeypatch.setenv("TAVILY_API_KEY", "dummy-tavily")
    monkeypatch.setenv("BRAVE_API_KEY", "dummy-brave")
    monkeypatch.setenv("LAST30DAYS_HOST_AGENT", "1")
    queries = []

    def replay(method, url, **kwargs):
        assert (method, url) == ("POST", TAVILY_URL)
        body = kwargs["json_data"]
        assert (body["start_date"], body["end_date"]) == (WINDOW_START, WINDOW_END)
        query = body["query"]
        queries.append(query)
        if query == f"{SUBJECT} X twitter handle":
            if failure == "timeout":
                raise http.DeadlineExceeded(dispatched=True)
            raise http.HTTPError(f"HTTP {failure}", status_code=failure)
        if query == QUERY:
            return {"results": [{"url": ARTICLE_URL, "title": SUBJECT, "content": ARTICLE}]}
        return {"results": []}

    monkeypatch.setattr(http, "request", replay)
    plan = {"intent": "opinion", "freshness_mode": "strict_recent", "cluster_mode": "none",
            "subqueries": [{"label": "primary", "search_query": QUERY, "ranking_query": QUERY,
                            "sources": ["grounding"]}]}
    assert run_skill("last30days", "--auto-resolve", "--web-backend=tavily",
                     "--plan", json.dumps(plan)) == 0
    assert f"{SUBJECT} news November 2026" in queries
    report = json.loads(capsys.readouterr().out)
    outcome = report["source_status"]["grounding"]
    assert outcome["state"] == "partial"
    assert outcome["lane_failure_state"] == state
    assert f"x_handle {state}" in outcome["detail"]
    assert outcome["items_returned"] == 1


@pytest.mark.parametrize("key", ["", "dummy-tavily"])
def test_tavily_preflight_reports_explicit_selection_without_network(key, run_skill, monkeypatch, capsys):
    if key:
        monkeypatch.setenv("TAVILY_API_KEY", key)
    monkeypatch.setenv("BRAVE_API_KEY", "dummy-brave")
    monkeypatch.setattr(http, "request", lambda *a, **kw: pytest.fail("Unexpected network request"))
    assert run_skill("last30days", "--preflight", "--web-backend=tavily") == 0
    report = json.loads(capsys.readouterr().out)
    assert report["credentials"]["tavily"]["present"] == bool(key)
    assert report["network"]["web_backend"] == ("tavily" if key else None)
    assert report["status"] == ("ready" if key else "action_needed")


@pytest.mark.parametrize("skill", ["last30days", "tita"])
@pytest.mark.parametrize("selection", [[], ["--web-backend=brave"]])
def test_both_keys_keep_brave_available(skill, selection, run_skill, monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "dummy-tavily")
    monkeypatch.setenv("BRAVE_API_KEY", "dummy-brave")
    requests = []

    def replay(method, url, **kwargs):
        requests.append((method, url))
        return {"web": {"results": []}}

    monkeypatch.setattr(http, "request", replay)
    assert run_skill(skill, *selection) == 0
    assert requests and all(method == "GET" and url.startswith("https://api.search.brave.com/")
                            for method, url in requests)


def test_jobs_general_web_search_uses_the_explicit_backend(run_skill, monkeypatch, capsys):
    monkeypatch.setenv("TAVILY_API_KEY", "dummy-tavily")
    monkeypatch.setenv("BRAVE_API_KEY", "dummy-brave")
    queries = []

    def replay(method, url, **kwargs):
        if method == "POST" and url == TAVILY_URL:
            queries.append(kwargs["json_data"]["query"])
            return {"results": []}
        if method == "GET" and not url.startswith("https://api.search.brave.com/"):
            # Let the ordinary ATS and employer-page lanes exhaust their
            # fixture paths so the Jobs general-web fallback can run.
            raise http.HTTPError("fixture page absent", status_code=404)
        pytest.fail(f"Unexpected request {method} {url}")

    monkeypatch.setattr(http, "request", replay)
    today = datetime.now(timezone.utc).date().isoformat()
    assert run_skill("last30days", "--web-backend=tavily", "--search=jobs", "--hiring-signals",
                     "--as-of", today, "--company", "Northwind:https://harbor.example") == 0
    assert any("Northwind careers jobs" in query for query in queries)
    assert "jobs" in json.loads(capsys.readouterr().out)["source_status"]

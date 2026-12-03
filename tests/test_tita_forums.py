"""Recorded public responses through the Tita skill's saved-output boundary."""
import json
from pathlib import Path
import sys

from lib import env, http, pipeline

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills/tita/scripts"))
import tita


def run_forum(tmp_path, monkeypatch, sources):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("LAST30DAYS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(env, "get_config", lambda **kw: {"INCLUDE_SOURCES": ",".join(sources)})
    monkeypatch.setattr(pipeline, "available_sources", lambda *a, **kw: sources)

    def offline(*args, **kw):
        raise AssertionError("unexpected network access in recorded run")

    monkeypatch.setattr(http.urllib.request, "urlopen", offline)
    assert tita.main(["Acme", "--save-dir", str(tmp_path), "--as-of", "2026-11-27"]) == 0
    archive, = tmp_path.rglob("archive.jsonl")
    rows = [json.loads(line) for line in archive.read_text().splitlines()]
    return rows, archive.with_name("brief.md").read_text()


def test_hn_archive_recovers_nested_reply_and_quotes_discussion_permalink(tmp_path, monkeypatch):
    hit = {"objectID": "50", "title": "Acme announces new pricing", "author": "submitter",
           "url": "https://dev.to/reporter/acme-pricing", "points": 120, "num_comments": 15,
           "created_at": "2026-11-20T00:00:00Z", "created_at_i": 1795132800}
    raw = "naaa, otra vez? 😩<br>  ahora sí. " + "Más. " * 130
    children = [{"id": i, "type": "comment", "author": f"reader{i}", "text": f"Acme comment {i}",
                 "points": 20, "created_at": "2026-11-22T12:00:00Z"} for i in range(51, 57)]
    children[-1]["children"] = [{"id": 60, "author": "sol", "type": "comment", "text": raw,
                                 "created_at": "2026-11-23T12:00:00Z"}]

    def retrieve(method, url, **kw):
        if "dev.to" in url:
            return [{"id": 602, "url": hit["url"], "title": "Acme announces new pricing",
                     "user": {"username": "reporter"}, "published_at": hit["created_at"]}]
        if "/search?" in url:
            return {"hits": [hit]}
        if "/items/50" in url:
            return {"id": 50, "type": "story", "children": children}
        if "firebaseio" in url:
            return {"kids": [r["id"] for r in children]}
        raise AssertionError(url)

    monkeypatch.setattr(http, "request", retrieve)
    from lib import devto
    devto.clear_cache()
    try:
        rows, brief = run_forum(tmp_path, monkeypatch, ["hackernews", "devto"])
    finally:
        devto.clear_cache()
    by_id = {r["id"]: r for r in rows}
    reply = by_id["hackernews:60"]
    assert reply["original_text"] == "naaa, otra vez? 😩\n  ahora sí. " + "Más. " * 130
    assert reply["metadata"]["source_html"] == raw
    assert reply["parent_id"] == "hackernews:56"
    assert by_id["hackernews:56"]["parent_id"] == "hackernews:50"
    assert reply["author"] == "sol" and reply["source_link_kind"] == "direct"
    assert by_id["hackernews:50"]["author"] == "submitter"
    quoted = by_id["hackernews:51"]
    assert f'archive.jsonl#L{rows.index(quoted) + 1}' in brief
    assert "https://news.ycombinator.com/item?id=51" in brief
    assert by_id["devto:article-602"]["source_url"] == hit["url"]
    assert by_id["hackernews:50"]["metadata"]["context_only"] is True
def test_github_discussion_keeps_flat_parent_and_unshortened_comment(tmp_path, monkeypatch):
    from lib import github

    issue_url = "https://github.com/acme/public/issues/42"
    post = {"id": 100, "number": 42, "html_url": issue_url, "title": "Acme pricing feedback",
            "body": "Acme plan pricing feedback", "created_at": "2026-11-20T00:00:00Z",
            "user": {"id": 1, "login": "op"}, "comments": 8,
            "reactions": {"total_count": 54}}
    low = " @lee I agree\npero ¿otra vez? 😩  " * 15
    comments = [{"id": n, "body": f"Acme public comment {n}", "user": {"login": f"reader{n}"},
                 "created_at": "2026-11-22T02:03:04Z", "reactions": {"total_count": 5},
                 "html_url": f"{issue_url}#issuecomment-{n}"} for n in range(201, 207)]
    comments[1]["html_url"] = issue_url  # The source supplied only its parent permalink.
    comments[2]["user"]["type"] = "Bot"
    comments.append({"id": 207, "body": low, "user": {"login": "sol", "id": 7},
                     "created_at": "2026-11-23T01:02:03Z", "reactions": {"total_count": 0}})

    def retrieve(url, **kw):
        from urllib.parse import parse_qs, urlsplit
        if "/search/issues?" in url:
            assert "is:public" in parse_qs(urlsplit(url).query)["q"][0]
            return {"items": [post]}
        if "/issues/42/comments?" in url:
            assert not kw.get("token")
            return comments
        raise AssertionError(url)

    monkeypatch.setattr(github, "_resolve_token", lambda token=None: "dummy-token")
    monkeypatch.setattr(github, "_fetch_json", retrieve)
    rows, brief = run_forum(tmp_path, monkeypatch, ["github"])
    by_native = {r["native_id"]: r for r in rows}
    reply = by_native["207"]
    assert reply["original_text"] == low and reply["author"] == "sol"
    assert reply["metadata"]["author_id"] == "7"
    assert by_native["202"]["source_link_kind"] == "parent"
    assert by_native["203"]["metadata"]["is_bot"]
    assert reply["parent_id"] == by_native["100"]["id"] == by_native["201"]["parent_id"]
    assert reply["source_url"] == issue_url and reply["source_link_kind"] == "parent"
    assert "https://github.com/acme/public/issues/42#issuecomment-201" in brief

def test_devto_comment_tree_keeps_native_html_and_depth(tmp_path, monkeypatch):
    from lib import devto
    from tests.test_devto import FakeApi, _article

    devto.clear_cache()
    article = _article(180, "Acme pricing", published="2026-11-20T11:00:00Z")
    nested = {"id_code": "abc2", "user": {"username": "sol"}, "body_html": "<p>😩</p><p>again?</p>",
              "created_at": "2026-11-23T14:00:00Z", "children": []}
    comment = {"id_code": "abc1", "user": {"username": "ana"}, "body_html": "<p>Acme concerns</p>",
               "created_at": "2026-11-22T12:00:00Z", "children": [nested]}
    monkeypatch.setattr(http, "request", FakeApi(search=[article], comments={"180": [comment]}))
    try:
        rows, brief = run_forum(tmp_path, monkeypatch, ["devto"])
    finally:
        devto.clear_cache()
    by_native = {r["native_id"]: r for r in rows}
    reply = by_native["abc2"]
    assert reply["original_text"] == "😩\n\nagain?"
    assert reply["metadata"]["source_html"] == nested["body_html"]
    assert reply["parent_id"] == by_native["abc1"]["id"]
    assert by_native["abc1"]["parent_id"] == by_native["180"]["id"]
    assert by_native["180"]["partial"]
    assert reply["source_url"] == "https://dev.to/sol/comment/abc2"

def test_v2ex_mention_does_not_invent_a_nested_parent(tmp_path, monkeypatch):
    from tests.test_v2ex import FakeApi, _hit, _reply

    body = "@lee  又来？😩\n第二行  "
    topic = _hit(401, "Acme pricing", replies=5)
    comment = dict(_reply("sol", body), id=99)
    monkeypatch.setattr(http, "request", FakeApi(hits=[topic], replies={"401": [comment]}))
    rows, _ = run_forum(tmp_path, monkeypatch, ["v2ex"])
    by_native = {r["native_id"]: r for r in rows}
    reply = by_native["99"]
    assert reply["parent_id"] == by_native["401"]["id"] == reply["metadata"]["thread_id"]
    assert reply["source_link_kind"] == "parent"
    assert reply["source_url"] == "https://www.v2ex.com/t/401"
    assert reply["original_text"] == body

def test_juejin_article_excerpt_and_reply_to_reply(tmp_path, monkeypatch):
    from tests.test_juejin import FakeApi, _row, _comment

    article = _row(401, "Acme pricing", brief=" Acme 价格 ", comments=5)
    comment = _comment("作者", "Acme 价格上涨")
    comment["comment_info"]["comment_id"] = "700"
    reply_info = {"reply_id": "701", "reply_content": " 谢谢。\n😩  ", "ctime": 1795667778,
                  "reply_to_reply_id": "0", "reply_to_comment_id": "700"}
    comment["reply_infos"] = [
        {"reply_info": reply_info, "user_info": {"user_name": "用户", "user_id": "795"}},
        {"reply_info": dict(reply_info, reply_id="702", reply_content="同意", reply_to_reply_id="701"),
         "user_info": {"user_name": "张三", "user_id": "796"}},
    ]
    monkeypatch.setattr(http, "request", FakeApi(pages=[[article]], comments={"401": [comment]}))
    rows, _ = run_forum(tmp_path, monkeypatch, ["juejin"])
    by_native = {r["native_id"]: r for r in rows}
    assert by_native["401"]["partial"] and by_native["401"]["original_text"] == " Acme 价格 "
    assert by_native["701"]["original_text"] == " 谢谢。\n😩  "
    assert by_native["701"]["parent_id"] == by_native["700"]["id"]
    assert by_native["702"]["parent_id"] == by_native["701"]["id"]
    assert by_native["701"]["source_link_kind"] == "parent"

def test_digg_retains_source_posts_beyond_quote_limit(tmp_path, monkeypatch):
    from lib import digg
    from tests.test_digg import _live_envelope, _source_row, _sources_answer, _stdout_for, _story

    story = _story(title="Acme pricing", published_at="2026-11-20T00:00:00Z",
                   tldr="A generated overview must not become a speaker.")
    posts = [_source_row(url=f"https://x.com/sol/status/{900 + i}", username="sol",
                         body=f" Acme — comment {i}\n😩  ") for i in range(10)]

    def cli(cmd, **kw):
        if cmd[1] == "posts":
            return _stdout_for(_sources_answer(*posts))
        if cmd[1] == "search":
            return _stdout_for(_live_envelope(story))
        raise AssertionError(cmd)

    monkeypatch.setattr(digg, "_is_available", lambda: True)
    monkeypatch.setattr(digg, "cli_searches_all_topics", lambda: True)
    monkeypatch.setattr(digg.subproc, "run_with_timeout", cli)
    rows, _ = run_forum(tmp_path, monkeypatch, ["digg"])
    by_id = {r["id"]: r for r in rows}
    row = by_id["x:909"]
    assert row["original_text"] == " Acme — comment 9\n😩  "
    assert row["author"] == "sol" and row["parent_id"] is None
    assert row["source_url"] == "https://x.com/sol/status/909"
    assert row["metadata"]["retrieved_via"] == "digg"
    assert all("generated overview" not in r["original_text"] for r in rows)

def test_forum_coverage_reports_unavailable_replies(tmp_path, monkeypatch):
    from tests.test_v2ex import FakeApi, _hit

    monkeypatch.setattr(http, "request", FakeApi(hits=[_hit(401, "Acme pricing", replies=5)],
                                                 fail={"replies"}))
    rows, brief = run_forum(tmp_path, monkeypatch, ["v2ex"])
    assert [r["native_id"] for r in rows] == ["401"]
    assert "topic replies could not be retrieved" in brief


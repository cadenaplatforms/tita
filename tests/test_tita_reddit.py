"""Exercise the command the Tita skill runs, with the recorded Reddit thread."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from lib import env, pipeline, reddit_session

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "tita" / "scripts"))


def test_reddit_thread_saved_through_skill(tmp_path, monkeypatch):
    import tita

    thread = json.loads((ROOT / "fixtures" / "reddit_session_thread.json").read_text())
    first = thread[1]["data"]["children"][0]["data"]
    low = "naaa, otra vez? 😩\n  ahora sí. " + "Más. " * 130
    first["replies"] = {"data": {"children": [{"kind": "t1", "data": {
        "id": "abc42", "parent_id": first["name"], "score": 0, "author": "sol",
        "created_utc": first["created_utc"], "body": low,
    }}]}}
    from lib import http, reddit_public

    def retrieve(topic, *args, **kwargs):
        session = SimpleNamespace(mark_public_sub=lambda sub: None)
        return [reddit_session.thread_post(thread, session)]

    def unexpected_network(*args, **kwargs):
        raise AssertionError("network attempted during recorded research")

    monkeypatch.setattr(http.urllib.request, "urlopen", unexpected_network)
    monkeypatch.setattr(reddit_public, "search_reddit_public", retrieve)
    monkeypatch.setattr(pipeline, "available_sources", lambda *a, **kw: ["reddit"])
    monkeypatch.setenv("LAST30DAYS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(env, "get_config", lambda **kwargs: {})
    assert tita.main(["Ghostty", "--save-dir", str(tmp_path), "--as-of", "2026-11-01"]) == 0
    brief_file, = tmp_path.rglob("brief.md")
    archive_file = brief_file.with_name("archive.jsonl")
    rows = [json.loads(line) for line in archive_file.read_text().splitlines()]
    brief = brief_file.read_text()
    assert all(word in brief for word in ("Ghostty", "reddit", "2026-10-02", "2026-11-01"))
    reply = next(row for row in rows if row["native_id"] == "t1_abc42")
    assert reply["original_text"] == low and "naaa" not in brief
    assert reply["author"] == "sol" and reply["contribution_type"] == "reply"
    parent = next(row for row in rows if row["id"] == reply["parent_id"])
    assert parent["native_id"] == first["name"]
    assert reply["source_link_kind"] == "parent"
    assert parent["source_url"] in brief
    assert f"archive.jsonl#L{rows.index(parent) + 1}" in brief
    assert parent["id"] in brief and first["body"] in brief
    assert "dummy-moderator" not in archive_file.read_text()
    assert reply["published_at"].startswith("2026-")


def test_keyless_and_scrapecreators_receive_before_display_limits(monkeypatch):
    import tita
    from lib import http, reddit, reddit_arctic, reddit_shreddit, source_capture
    from tita_reddit import decode
    content = "Wait — why?\nline two  " * 55
    post = {"id": "abc", "title": "Acme", "selftext": content,
            "permalink": "/r/example/comments/abc/", "author": "reader"}
    row = {"id": "rt", "body": content, "score": 0, "parent_id": "t3_abc"}
    records = []
    def capture(platform, event, raw, context):
        records.extend(decode(event, raw, context))
    with source_capture.observe(capture):
        monkeypatch.setattr(http, "get", lambda *a, **kw: {"comments": [row]})
        reddit.fetch_post_comments("https://www.reddit.com/r/example/comments/abc/", "dummy")
        monkeypatch.setattr(reddit_arctic, "_archive_get",
                            lambda *a, **kw: {"data": [{"kind":"t1", "data": dict(row, id="ar")}]})
        reddit_arctic.fetch_comment_tree("abc")
        reddit_arctic._normalize_listing_row(post)
        html = ('<shreddit-comment thingId="t1_ht" postId="t3_abc" depth="0" score="0">'
                '<div id="t1_ht-post-rtjson-content"><p>again? 😩<br>line 2</p>'
                '<p>second paragraph</p></div></shreddit-comment>')
        monkeypatch.setattr(http, "reddit_keyless_get_text", lambda *a, **kw: html)
        reddit_shreddit.fetch_comments("https://www.reddit.com/r/example/comments/abc/")
    by_id = {r.native_id: r for r in records}
    for native in ("t3_abc", "t1_ar", "t1_rt"):
        assert by_id[native].original_text == content
    assert by_id["t1_ht"].original_text == "again? 😩\nline 2\n\nsecond paragraph"
    assert by_id["t1_ht"].parent_id == "reddit:t3_abc"


def test_parent_only_permalink_is_labelled_and_comment_urls_recover_ids():
    from tita_reddit import decode
    parent = "/r/example/comments/abc/news/"
    rows = [{"id": "nested", "body": "Again?", "depth": 2, "permalink": parent},
            {"body": "Still no.", "permalink": parent + "reply42/"}]
    first, second = decode("comments", rows, {"parent": "t3_abc", "parent_url": "https://www.reddit.com" + parent})
    assert first.parent_id is None
    assert first.metadata["thread_id"] == "reddit:t3_abc"
    assert first.source_link_kind == "parent"
    assert second.native_id == "t1_reply42" and second.source_link_kind == "direct"



def test_search_comments_wait_for_public_visibility_and_keep_paragraphs():
    from lib import source_capture
    from tita_reddit import decode
    html = (ROOT / "fixtures/reddit_session_comments.html").read_text()
    session = SimpleNamespace(alive=False, named=frozenset(), is_public_sub=lambda sub: sub == "unixporn")
    found = reddit_session.Discovery()
    records = []
    with source_capture.observe(lambda p, e, data, ctx: records.extend(decode(e, data, ctx))):
        reddit_session._comment_hits(session, html, found)
        assert not records
        hydrate = reddit_session.hydrator(session, found, deadline=None)
        hydrate(found.refs)
    assert records
    assert all("unixporn" in row.source_url for row in records)
    assert all(row.partial for row in records)
    assert any(row.metadata.get("source_html") for row in records if row.contribution_type == "comment")


def test_public_search_card_bylines_reach_the_saved_archive(monkeypatch, tmp_path):
    import tita
    from lib import reddit_public

    html = (ROOT / "fixtures/reddit_session_comments.html").read_text()
    session = SimpleNamespace(alive=False, named=frozenset(),
                              is_public_sub=lambda sub: sub in {"unixporn", "kde", "neovim"})
    def recorded(*args, **kwargs):
        found = reddit_session.Discovery()
        reddit_session._comment_hits(session, html, found)
        reddit_session.hydrator(session, found, deadline=None)(found.refs)
        return []
    monkeypatch.setattr(reddit_public, "search_reddit_public", recorded)
    monkeypatch.setattr(env, "get_config", lambda: {"LAST30DAYS_DEFAULT_SEARCH": "reddit", "FROM_BROWSER": "off"})
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("LAST30DAYS_CONFIG_DIR", str(tmp_path / "config"))
    # Run once per public parent title so all four relevant cards reach the archive.
    subjects = {hit["title"] for hit in reddit_session.parse_comments(html)}
    captured = {}
    for i, subject in enumerate(subjects):
        destination = tmp_path / str(i)
        assert tita.main([subject, "--save-dir", str(destination), "--as-of", "2026-11-30"]) == 0
        archive, = destination.rglob("archive.jsonl")
        for line in archive.read_text().splitlines():
            row = json.loads(line)
            if row["contribution_type"] == "comment":
                captured[row["native_id"]] = row["author"]
    assert captured == {"t1_19so7pzf8h8v6": "True_Extreme6205", "t1_19so2yy20amip": "throttlemeister",
                        "t1_19snuxwudt5a9": "IGTHSYCGTH", "t1_19sntogjj36yr": "IGTHSYCGTH"}

"""Recorded public responses through the same adapters observed by /tita."""
import sys
from pathlib import Path

from lib import source_capture, x_api, xurl_x

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tita/scripts"))
import tita


def collect(run):
    rows = []

    def on_response(platform, event, raw, context):
        rows.extend(tita.DECODERS[platform](event, raw, context))

    with source_capture.observe(on_response):
        run()
    return rows


def test_x_native_posts_references_and_original_dates():
    words = " Acme: ¿otra vez? 😩\n" * 50
    original = dict(id="101", text="Acme raised prices.", author_id="1", created_at="2025-12-01T13:00:00Z")
    page = {
        "includes": {"users": [{"id":"1", "username":"acme"}, {"id":"2", "username":"sol"}],
                     "tweets":[original]},
        "data": [
            dict(id="102", author_id="2", note_tweet={"text":words}, text="truncated",
                 referenced_tweets=[{"type":"replied_to", "id":"101"}]),
            dict(id="103", author_id="2", text="fair enough",
                 referenced_tweets=[{"type":"quoted", "id":"101"}]),
            dict(id="104", author_id="2", text="RT @acme: Acme raised prices.",
                 referenced_tweets=[{"type":"retweeted", "id":"101"}]),
        ],
    }
    for parser in [x_api.parse_v2_response, xurl_x.parse_x_response]:
        rows = {r.id:r for r in collect(lambda: parser(page))}
        assert rows["x:102"].original_text == words
        assert rows["x:102"].parent_id == "x:101"
        assert rows["x:101"].published_at == "2025-12-01T13:00:00Z"
        assert rows["x:101"].author == "acme"
        assert rows["x:103"].original_text == "fair enough"
        assert rows["x:103"].metadata["quoted_id"] == "x:101"
        assert rows["x:104"].original_text == ""
        assert rows["x:104"].contribution_type == "repost"
        assert rows["x:104"].metadata["reposted_id"] == "x:101"


def test_bird_and_xquik_agree_on_the_original_across_lanes(monkeypatch):
    from lib import bird_x, http, xquik
    sol = {"username": "sol"}
    original = {"id": "123456789012345678", "text": " Acme\nchanged. ", "author": sol}
    quoted = {"id": "223456789012345678", "text": "I disagree.", "author": sol, "quotedTweet": original}
    reply = {"id": "323456789012345678", "text":"again?", "author": sol,
             "inReplyToStatusId":original["id"]}
    repost = {"id": "423456789012345678", "text":"RT @sol: Acme", "author": sol, "retweetedTweet":original}
    page = {"tweets": [quoted, reply, repost]}
    monkeypatch.setattr(http, "get", lambda *a, **kw: page)
    for run in (lambda: bird_x.parse_bird_response(page),
                lambda: xquik.search_xquik("Acme", "2026-11-01", "2026-11-30", token="dummy", depth="quick")):
        rows = {r.native_id:r for r in collect(run)}
        assert rows[original["id"]].original_text == " Acme\nchanged. "
        assert rows[reply["id"]].parent_id == "x:" + original["id"]
        assert rows[quoted["id"]].metadata["quoted_id"] == rows[original["id"]].id
        assert rows[repost["id"]].contribution_type == "repost"


def test_tita_host_x_archive_preserves_validated_native_envelope(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    import json
    from lib import env, pipeline, x_envelope
    from types import SimpleNamespace
    native = "1895556496036921344"  # 2025-02-28
    when = x_api._decode_snowflake(native).date().isoformat()
    words = " Acme & friends\nsecond line  "
    path = tmp_path / "posts.json"
    path.write_text(json.dumps({"schema": x_envelope.SCHEMA, "provider":"x-native",
       "generated_at":datetime.now(timezone.utc).isoformat(), "topic":"Acme", "status":"ok",
       "window":{"from":"2025-01-31", "to":"2025-03-02"}, "calls":[{"lane":"topic",
       "posts":[{"id":native, "text":words, "author_handle":"sol", "created_at":when,
       "referenced_tweets":[{"type":"quoted", "id":"1888888888888888888"}]}]}]}))

    def run(**kwargs):
        assert kwargs["x_posts"].take_topic()
        return SimpleNamespace(range_from="2025-01-31", range_to="2025-03-02", source_status={})
    monkeypatch.setattr(env, "get_config", lambda: {})
    monkeypatch.setattr(pipeline, "run", run)
    assert tita.main(["Acme", "--save-dir", str(tmp_path), "--as-of", "2025-03-02",
                      "--x-posts", str(path)]) == 0
    archived, = tmp_path.rglob("archive.jsonl")
    row = json.loads(archived.read_text())
    assert row["id"] == "x:" + native and row["original_text"] == words
    assert row["metadata"]["quoted_id"] == "x:1888888888888888888"


def test_generated_x_results_report_coverage_without_attributing_words():
    import json
    from lib import grok_x, xai_x
    events = []
    with source_capture.observe(lambda p, e, raw, ctx: events.append((p, e, raw))):
        grok_x.parse_x_response({"text": json.dumps([{"id":"1895556496036921344", "handle":"sol",
                                                      "text":"A model retelling."}])})
        xai_x.parse_x_response({"output":json.dumps({"items":[{"url":"https://x.com/sol/status/1895556496036921344",
                                                              "text":"A model retelling."}]})})
    assert len(events) == 2
    assert all(p == "x" and e == "gap" and "A model retelling" not in raw for p, e, raw in events)


def test_bluesky_native_quote_and_reply_and_truthsocial_reblog():
    from lib import bluesky, truthsocial
    old = "at://did:plc:aa/app.bsky.feed.post/a"
    new = "at://did:plc:bb/app.bsky.feed.post/b"
    origin = {"uri":old, "author":{"handle":"official.test", "did":"did:plc:aa"},
              "value":{"text":"Acme update.", "createdAt":"2025-02-01"}}
    row = {"uri":new, "author":{"handle":"reader.test","did":"did:plc:bb"},
           "record":{"text":"again? 😩\ncan we opt out?", "createdAt":"2026-11-30",
                     "reply":{"parent":{"uri":old}, "root":{"uri":old}},
                     "embed":{"$type":"app.bsky.embed.record", "record":{"uri": old}}},
           "embed":{"$type":"app.bsky.embed.record#view", "record":origin}}
    bsky = {r.native_id:r for r in collect(lambda: bluesky.parse_bluesky_response({"posts":[row]}))}
    assert bsky[new].metadata["quoted_id"] == bsky[old].id == bsky[new].parent_id
    assert bsky[old].original_text == "Acme update." and bsky[new].original_text.startswith("again? 😩\n")
    assert bsky[new].metadata["author_id"] == "did:plc:bb"

    old_status = {"id":"1", "content":"<p>Acme &amp; me.<br>It’s fine.</p><p>OK?</p>",
                  "account":{"acct":"sol"}, "created_at":"2025-02-01", "url":"https://truthsocial.com/@sol/1"}
    statuses = [{"id":"2", "account":{"acct":"pat"}, "reblog":old_status, "created_at":"2026-11-30"},
                {"id":"3", "account":{"acct":"reader"}, "in_reply_to_id":"1", "content":"<p>again?</p>"},
                {"id":"4", "visibility":"private", "content":"<p>private</p>"}]
    truth = {r.native_id:r for r in collect(lambda: truthsocial.parse_truthsocial_response({"statuses":statuses}))}
    assert truth["2"].original_text == "" and truth["2"].metadata["reposted_id"] == truth["1"].id
    assert truth["1"].metadata["source_html"] == old_status["content"]
    assert truth["1"].original_text == "Acme & me.\nIt’s fine.\n\nOK?"
    assert truth["3"].parent_id == truth["1"].id and "4" not in truth


def test_linkedin_search_comments_profile_excerpts_and_deepline_quotes():
    from lib import deepline, linkedin
    post = {"url":"https://www.linkedin.com/posts/acme_activity-123456789-update", "description":"Acme updated.",
            "author":{"name":"Acme"}, "datePublished":"2026-11-01",
            "comments":[{"author":"Reader", "text":" Why?\nAgain?", "id":"42"}]}
    rows = {r.id:r for r in collect(lambda: linkedin.parse_linkedin_response({"posts":[post]}))}
    assert rows["linkedin:42"].parent_id == "linkedin:123456789"
    assert rows["linkedin:42"].original_text == " Why?\nAgain?"
    assert rows["linkedin:42"].source_link_kind == "parent"
    original = {"id":"123456789", "content":"Acme updated.", "author":{"name":"Acme"}}
    quote = {"id":"222", "content":"Great!", "author":{"name":"Reader"}, "repost":original}
    repost = {"id":"223", "content":"", "author":{"name":"Reader"}, "repost":original}
    rows = {r.id:r for r in collect(lambda: deepline.parse_posts({"result":{"data":{"elements":[quote, repost]}}}))}
    assert rows["linkedin:222"].metadata["quoted_id"] == rows["linkedin:123456789"].id
    assert rows["linkedin:223"].contribution_type == "repost" and rows["linkedin:223"].original_text == ""
    article, = collect(lambda: linkedin.parse_profile_articles({"name":"Ana", "articles":[
        {"headline":"Acme’s update", "url":"https://www.linkedin.com/pulse/update", "datePublished":"2026-11-01"}]}))
    assert article.partial and article.original_text == "Acme’s update"


def test_configured_social_feeds_keep_data_before_ranking(monkeypatch):
    from lib import http, pinterest, stocktwits, telegram, threads, xiaohongshu_api
    words = " Acme?  😩\n" * 100
    monkeypatch.setattr(http, "get", lambda *a, **kw: {"threads":[
        {"id":str(i), "code":f"short{i}", "user":{"username":"Sol"}, "caption":{"text":words}}
        for i in range(100)]})
    trows = collect(lambda: threads.search_threads("Acme", "2026-11-01", "2026-11-30", "quick", "dummy"))
    assert len(trows) == 100 and trows[-1].original_text == words
    monkeypatch.setattr(http, "get", lambda *a, **kw: {"pins":[{"id":"101", "description":words,
        "pinner":{"username":"Sol"}, "link":"https://example.org/off-site"}]})
    pin, = collect(lambda: pinterest.search_pinterest("Acme", "2026-11-01", "2026-11-30", "quick", "dummy"))
    assert pin.original_text == words and pin.source_url == "https://www.pinterest.com/pin/101/"
    monkeypatch.setattr(http, "get", lambda *a, **kw: {"success":True, "channel":{"handle":"acme_news"},
        "posts":[{"id":"11", "text":words, "reply_to_message_id":9, "date":"2026-11-30"}]})
    tg, = collect(lambda: telegram.search_telegram("Acme", "2026-11-01", "2026-11-30", "quick",
                                                     "dummy", {"TELEGRAM_SOURCES":"acme_news"}))
    assert tg.original_text == words and tg.parent_id == "telegram:acme_news/9"
    monkeypatch.setattr(stocktwits, "_get_json", lambda *a, **kw: {"messages":[
        {"id":12, "body":words, "user":{"username":"Sol"}, "created_at":"2026-11-01"}]})
    stock, = collect(lambda: stocktwits.search_stocktwits("$ACME"))
    assert stock.original_text == words and stock.source_url == "https://stocktwits.com/Sol/message/12"
    monkeypatch.setattr(http, "get", lambda *a, **kw: {"data":{"is_logged_in":True}})
    monkeypatch.setattr(http, "post", lambda *a, **kw: {"data":{"feeds":[{"id":"note-87","xsecToken":"dummy-secret",
        "noteCard":{"displayTitle":"Acme", "displayDesc":words, "user":{"nickname":"Sol"}}}]}})
    note, = collect(lambda: xiaohongshu_api.search_feeds("Acme", "2026-11-01", "2026-11-30", "http://localhost:18060/"))
    assert note.original_text == words and note.author == "Sol" and note.partial
    assert "dummy-secret" not in repr(note)


def test_repeated_x_text_without_native_target_never_becomes_new_words():
    from lib import bird_x
    page = {"tweets": [
        {"id":"101", "text":"RT @sol: Acme is expensive.", "isRetweet":True, "author":{"username":"river"}},
        {"id":"102", "text":" Acme’s…", "truncated":True, "author":{"username":"sol"}},
    ]}
    rows = {row.native_id:row for row in collect(lambda: bird_x.parse_bird_response(page))}
    assert rows["101"].contribution_type == "repost" and rows["101"].original_text == ""
    assert "reposted_id" not in rows["101"].metadata
    assert rows["102"].partial and rows["102"].original_text == " Acme’s…"


def test_linkedin_comment_citations_distinguish_author_profiles_and_parent_links():
    from lib import linkedin
    post = {"url":"https://www.linkedin.com/posts/sol_activity-71", "text":"On Acme.",
            "comments":[{"text":"why?", "author":"Ana", "linkedinUrl":"https://www.linkedin.com/in/ana"},
                        {"text":"because", "author":"Rio", "url":"https://www.linkedin.com/posts/sol_activity-71"}]}
    rows = collect(lambda: linkedin.parse_linkedin_response({"posts":[post]}))
    for child in rows[1:]:
        assert child.id != "linkedin:71" and child.parent_id == "linkedin:71"
        assert child.source_link_kind == "parent" and child.source_url == post["url"]

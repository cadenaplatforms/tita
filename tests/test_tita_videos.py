"""Exercise Tita's video records through its source adapters, offline."""
import json
from pathlib import Path
import sys

from lib import http, instagram, source_capture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tita/scripts"))
import tita


def collect(records, gaps=None):
    def capture(platform, event, data, context):
        if event == "gap":
            if gaps is not None:
                gaps.append((platform, data))
        elif platform in tita.DECODERS:
            records.extend(tita.DECODERS[platform](event, data, context))
    return source_capture.observe(capture)


def test_instagram_nested_reply_survives_display_selection(monkeypatch):
    low = " 😩 ¿otra vez?\n  " + "De verdad. " * 60
    observed = []
    def recorded(url, **kwargs):
        if url.endswith("/comments"):
            return {"comments": [
                {"pk": "11", "text": "Fair.", "comment_like_count": 20},
                {"pk": "12", "text": "Again?", "preview_child_comments": [
                    {"pk": "13", "text": low, "created_at": "2026-11-23T12:33:00Z",
                     "user": {"username": "sol", "pk": "77"}}]},
            ]}
        return {"reels": [{"pk": "123", "code": "ABC123", "owner": {"username": "studio"},
                           "caption": {"text": "Acme raised prices\n again."},
                           "taken_at": "2026-11-23T10:00:00Z"}]}
    monkeypatch.setattr(http, "get", recorded)
    with collect(observed):
        items = instagram.search_instagram("Acme", "2026-11-01", "2026-12-01", token="dummy")["items"]
        instagram.enrich_with_comments(items, "dummy", max_comments=1)
    assert len(items[0]["top_comments"]) == 1
    by_native = {r.native_id: r for r in observed}
    reply = by_native["13"]
    assert reply.original_text == low and reply.contribution_type == "reply"
    assert reply.author == "sol" and reply.metadata["author_id"] == "77"
    assert reply.parent_id == by_native["12"].id
    caption = next(r for r in observed if r.contribution_type == "caption")
    assert caption.original_text == "Acme raised prices\n again." and caption.author == "studio"
    assert by_native["12"].parent_id == caption.id
    assert reply.source_link_kind == "parent" and reply.published_at.startswith("2026-11-23")


def test_tiktok_public_and_keyed_lanes_archive_caption_and_full_replies(monkeypatch):
    from lib import tiktok
    observed = []
    def recorded(url, **kw):
        if "/comment" in url:
            return {"comments": [{"cid": "1", "text": "ok", "reply_comment": [
                {"cid": "2", "text": "en serio?\n 😩", "user": {"uid": 77, "unique_id": "sol"},
                 "reply_id": "1", "translated_text": "Really?", "create_time": 1795478400}]}]}
        return {"search_item_list": [{"aweme_info": {
            "aweme_id": "123456789", "desc": "Acme\n 📺", "create_time": 1795478400,
            "author": {"unique_id": "studio", "uid": "42"}}}]}
    monkeypatch.setattr(http, "get", recorded)
    with collect(observed):
        items = tiktok.search_tiktok("Acme", "2026-11-01", "2026-12-01", token="dummy")["items"]
        for public in (True, False):
            tiktok.enrich_with_comments(items, "dummy", max_comments=1, public=public)
    caption = next(r for r in observed if r.contribution_type == "caption")
    assert caption.original_text == "Acme\n 📺" and caption.metadata["author_id"] == "42"
    replies = [r for r in observed if r.contribution_type == "reply"]
    assert len(replies) == 2 and replies[0] == replies[1]
    reply = replies[0]
    assert reply.original_text == "en serio?\n 😩" and reply.metadata["translation"] == "Really?"
    assert reply.metadata["thread_id"] == caption.id and reply.metadata["author_id"] == "77"


def test_youtube_comment_dump_preserves_channel_caption_and_unselected_reply(monkeypatch):
    from types import SimpleNamespace
    from lib import youtube_yt
    raw = {"id": "abc123def45", "channel": "Studio", "channel_id": "UC100",
           "description": "Acme changed our plan.\n" + "detail " * 110, "upload_date": "20261124",
           "comments": [{"id": "11", "author": "Viewer", "parent": "root", "text": "Again?"},
                        {"id": "12", "author": "Studio", "parent": "11", "text": "  yeah. 😩\n",
                         "author_is_uploader": True, "author_id": "UC100", "timestamp": 1795478400}]}
    monkeypatch.setattr(youtube_yt, "is_ytdlp_installed", lambda: True)
    monkeypatch.setattr(youtube_yt, "_run_ytdlp",
                        lambda *a, **kw: SimpleNamespace(stdout=json.dumps(raw), returncode=0))
    observed = []
    with collect(observed):
        youtube_yt.enrich_with_comments([{"video_id": raw["id"]}], "", max_comments=1)
    by_native = {r.native_id: r for r in observed}
    caption = by_native[raw["id"]]
    assert caption.author == "Studio" and caption.original_text.endswith("detail " * 110)
    assert caption.published_at == "2026-11-24"
    reply = by_native["12"]
    assert reply.parent_id == by_native["11"].id and by_native["11"].parent_id == caption.id
    assert reply.source_url.endswith("watch?v=abc123def45&lc=12") and reply.source_link_kind == "direct"
    assert reply.original_text == "  yeah. 😩\n" and reply.metadata["is_uploader"] is True


def test_transcript_excerpts_are_separate_from_caption_and_preserve_supplied_speaker(monkeypatch):
    from lib import tiktok, youtube_yt
    snippets = [{"text": "¡Otra vez!\n   😩", "startMs": 0, "endMs": 1500,
                 "translated_text": "Again!"}, {"text": "Exactly.", "speaker": "Interviewee"}]
    def recorded(url, **kwargs):
        if url.endswith("/search"):
            return {"videos": [{"id": "abc123def45", "title": "Interview about Acme",
                                "description": "First lines…", "channel": {"title": "Studio"},
                                "upload_date": "20261124"}]}
        return {"transcript": snippets, "transcripts": snippets}
    monkeypatch.setattr(http, "get", recorded)
    observed = []
    with collect(observed):
        youtube_yt.search_youtube_sc("Acme", "2026-11-01", "2026-12-01", token="dummy")
        for adapter, url in ((tiktok, "https://www.tiktok.com/@studio/video/123456789"),
                             (instagram, "https://www.instagram.com/reel/AB123/")):
            adapter.fetch_captions([{"url": url, "video_id": "123456789", "author_name": "studio",
                                     "date": "2026-11-24", "text": "caption"}], token="dummy")
    caption = next(r for r in observed if r.contribution_type == "caption")
    assert caption.partial and caption.author == "Studio"
    for platform in ("youtube", "instagram", "tiktok"):
        segments = [r for r in observed if r.platform == platform and r.contribution_type == "transcript"]
        assert len(segments) == 2 and all(s.partial for s in segments)
        assert segments[0].original_text == "¡Otra vez!\n   😩" and segments[0].author is None
        assert segments[0].metadata["translation"] == "Again!"
        assert segments[1].author == "Interviewee"
        assert segments[0].source_url and segments[0].parent_id
        if platform == "youtube":
            assert segments[0].parent_id == caption.id


def test_oss_retains_public_fields_and_original_vtt_cue(monkeypatch, tmp_path):
    from lib import shortform_oss, youtube_yt
    from types import SimpleNamespace
    observed = []
    video = {"uploader": "studio", "uploader_id": "channel-10", "timestamp": 1795478400,
             "description": "  Acme prices! 😩\n" + "word " * 550,
             "http_headers": {"Authorization": "dummy-private"},
             "url": "https://example.invalid/private?signature=dummy-private"}
    monkeypatch.setattr(youtube_yt, "is_ytdlp_installed", lambda: True)
    with collect(observed):
        for platform, code, url in (("instagram", "ABC123", "https://www.instagram.com/reel/ABC123/"),
                                    ("tiktok", "123456789", "https://www.tiktok.com/@studio/video/123456789")):
            raw = dict(video, id=code, webpage_url=url)
            monkeypatch.setattr(shortform_oss.subproc, "run_with_timeout",
                                lambda *a, **kw: SimpleNamespace(stdout=json.dumps(raw)))
            shortform_oss.enrich_urls(platform, [url], "Acme")
        monkeypatch.setattr(youtube_yt, "is_ytdlp_installed", lambda: False)
        monkeypatch.setattr(youtube_yt, "_fetch_transcript_direct", lambda *a, **kw:
            "WEBVTT\n\n00:00:00.000 --> 00:00:01.500\n  hola\n ¿otra vez? 😩\n\n")
        youtube_yt.fetch_transcript("abc123def45", str(tmp_path))
    assert len(observed) == 3
    assert all(r.original_text == video["description"] and r.author == "studio" for r in observed[:2])
    assert all("dummy-private" not in repr(r) for r in observed)
    assert observed[-1].original_text == "  hola\n ¿otra vez? 😩"
    assert observed[-1].author is None and observed[-1].partial


def test_instagram_detail_includes_graphql_replies_and_reports_incomplete_thread(monkeypatch):
    observed, gaps = [], []
    body = "  todavía 😩\n " + "full. " * 100
    def recorded(url, **kw):
        if "/google/search" in url:
            return {"results": [{"url": "https://www.instagram.com/reel/ABC123/"}]}
        if url.endswith("/post"):
            return {"data": {"xdt_shortcode_media": {
                "id": "123", "shortcode": "ABC123", "taken_at_timestamp": 1795478400,
                "edge_media_to_caption": {"edges": [{"node": {"text": "Acme discussion"}}]},
                "edge_media_to_parent_comment": {"count": 4, "edges": [{"node": {
                    "id": "1", "text": "Again?", "owner": {"username": "sol"},
                    "edge_threaded_comments": {"count": 2, "edges": [{"node": {
                        "id": "2", "text": body, "owner": {"id": "88", "username": "luna"},
                        "created_at": 1795478400}}]}}}]}
            }}}
        return {"reels": []}
    monkeypatch.setattr(http, "get", recorded)
    with collect(observed, gaps):
        instagram.search_instagram("Acme", "2026-11-01", "2026-12-01", token="dummy")
    reply = next(r for r in observed if r.original_text == body)
    assert reply.parent_id == next(r.id for r in observed if r.native_id == "1")
    assert reply.author == "luna" and reply.metadata["author_id"] == "88"
    assert any(platform == "instagram" and "replies" in message for platform, message in gaps)


def test_youtube_comment_excerpt_retains_reported_language_and_pagination_gap(monkeypatch):
    from lib import youtube_yt
    monkeypatch.setattr(youtube_yt, "is_ytdlp_installed", lambda: False)
    monkeypatch.setattr(http, "get", lambda *a, **kw: {
        "comments": [{"commentId": "Ugz12", "text": "Again…", "original_text": "¿De nuevo…",
                      "partial": True, "author": {"handle": "@sol", "channelId": "UC99"},
                      "publishedTimeText": "3 days ago", "engagement": {"likes": 7}}],
        "continuationToken": "dummy-page",
    })
    observed, gaps = [], []
    with collect(observed, gaps):
        youtube_yt.enrich_with_comments([{"video_id": "abc123def45"}], "dummy")
    remark, = observed
    assert remark.original_text == "¿De nuevo…" and remark.partial
    assert remark.metadata["translation"] == "Again…" and remark.metadata["author_id"] == "UC99"
    assert remark.metadata["source_date"] == "3 days ago" and remark.score == 7
    assert any("page" in gap for _, gap in gaps)


def test_search_result_beyond_display_cap_retains_its_embedded_comments(monkeypatch):
    rows = [{"code": f"REEL{x}", "caption": "Acme", "owner": {"username": "studio"},
             "taken_at": "2026-11-24"} for x in range(12)]
    rows[-1]["preview_comments"] = [{"pk": "12", "text": " 😩 ", "user": {"username": "sol"}}]
    monkeypatch.setattr(http, "get", lambda *a, **kw: {"reels": rows})
    observed = []
    with collect(observed):
        items = instagram.search_instagram("Acme", "2026-11-01", "2026-12-01",
                                           depth="quick", token="dummy")["items"]
    assert len(items) == 10
    remark = next(r for r in observed if r.contribution_type == "comment")
    assert remark.original_text == " 😩 " and remark.author == "sol"
    assert remark.parent_id == next(r.id for r in observed if r.source_url.endswith("/REEL11/")
                                    and r.contribution_type == "caption")


def test_restricted_ytdlp_publication_and_its_comments_are_not_public_evidence():
    from lib import youtube_yt

    observed = []
    raw = {"id": "abc123def45", "availability": "subscriber_only",
           "description": "A members-only update", "channel": "Studio",
           "comments": [{"id": "11", "author": "Viewer", "text": "Private audience reply"}]}
    with collect(observed):
        youtube_yt.capture_ytdlp_video("youtube", raw)
    assert observed == []


def test_private_instagram_media_does_not_seed_comment_collection(monkeypatch):
    observed = []
    reel = {"pk": "123", "code": "ABC123", "owner": {"username": "studio", "is_private": True},
            "caption": {"text": "An update for followers"}, "taken_at": "2026-11-23T10:00:00Z"}
    monkeypatch.setattr(http, "get", lambda *a, **k: {"reels": [reel]})
    with collect(observed):
        items = instagram.search_instagram("Acme", "2026-11-01", "2026-12-01", token="dummy")["items"]
    assert not observed and not items

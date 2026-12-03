"""Recorded native X responses through the ordinary Tita run and both saved files."""
import json
from pathlib import Path
import sys

import pytest

from lib import env, http

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tita/scripts"))
import tita


def post(native, text, when, *, parent=None, repost=None):
    row = {"id": str(native), "text": text, "created_at": when, "author_id": str(native)}
    if parent or repost:
        row["referenced_tweets"] = [{"type": "replied_to" if parent else "retweeted",
                                     "id": str(parent or repost)}]
    return row


def recorded_x(monkeypatch, posts):
    def recorded(url, **kwargs):
        assert url.startswith("https://api.x.com/2/tweets/search/")
        return {"data": posts, "includes": {"users": [
            {"id": row["author_id"], "username": "acct" + row["author_id"]} for row in posts
        ]}, "meta": {"result_count": len(posts)}}

    monkeypatch.setattr(http, "get", recorded)
    monkeypatch.setattr(env, "get_config", lambda **kwargs: {
        "LAST30DAYS_X_BACKEND": "xapi", "X_BEARER_TOKEN": "dummy-recording",
        "LAST30DAYS_DEFAULT_SEARCH": "x", "FROM_BROWSER": "off",
    })


def research(monkeypatch, tmp_path, subject, posts, *args):
    recorded_x(monkeypatch, posts)
    tita.main([subject, "--as-of", "2026-11-30", "--save-dir", str(tmp_path), *args])
    archive, = tmp_path.rglob("archive.jsonl")
    return ({row["id"]: row for row in map(json.loads, archive.read_text().splitlines())},
            archive.with_name("brief.md").read_text())


def test_publication_window_uses_each_remark_and_keeps_needed_old_context(monkeypatch, tmp_path):
    rows, brief = research(monkeypatch, tmp_path, "Northwind", [
        post(101, "Northwind announced the new timetable.", "2026-05-01"),
        post(102, "¿Otra vez?", "2026-11-29", parent=101),
        post(103, "Northwind used to be reliable.", "2026-05-02"),
        post(104, "RT Northwind used to be reliable.", "2026-11-29", repost=103),
        post(105, "Northwind refunded us.", None),
        post(106, "Northwind surprised us.", "2026-12-01"),
        post(107, "I love the camera on this phone.", "2026-11-28"),
        post(108, "I don't understand.", "2026-11-27", parent=106),
    ])
    assert set(rows) == {"x:101", "x:102"}
    assert rows["x:101"]["metadata"]["window_role"] == "context"
    assert rows["x:102"]["parent_id"] == "x:101"
    assert rows["x:102"]["metadata"]["window_role"] == "current"
    assert "¿Otra vez?" in brief and "Northwind used to be reliable" not in brief
    assert "publication date" in brief.lower()


def test_person_identity_is_grounded_and_independent_replies_survive(monkeypatch, tmp_path):
    rows, _ = research(monkeypatch, tmp_path, "Dana Okafor", [
        post(201, "Northwind sigue sin hacer reembolsos.", "2026-11-25"),
        post(202, "Dana Okafor joue du violoncelle ce soir.", "2026-11-26"),
        post(203, "Dana Okafor de Northwind a répondu à ma lettre.", "2026-11-27"),
        post(204, "Por fin.", "2026-11-28", parent=203),
        post(205, "Dana Okafor devrait y répondre.", "2026-11-29", parent=201),
        post(206, "The concert was packed.", "2026-11-15"),
        post(207, "Meanwhile Dana Okafor at Northwind called me back.", "2026-11-30", parent=206),
    ], "--person", "--identity-anchor", "Northwind")
    assert set(rows) == {"x:203", "x:204", "x:205", "x:207"}
    assert rows["x:207"]["parent_id"] == "x:206"


def test_confirmed_account_supplies_subject_context_without_a_name_match(monkeypatch, tmp_path):
    posts = [
        post(301, "A partir de mañana abrimos a las 6.", "2026-05-01"),
        post(302, "终于可以早一点了！", "2026-11-29", parent=301),
        post(303, "Thanks @acct301 for the extra shift.", "2026-11-30"),
        post(304, "Love the new phone", "2026-11-30"),
    ]
    rows, _ = research(monkeypatch, tmp_path, "Rosa Díaz", posts,
                       "--person", "--subject-account", "x:@acct301")
    assert set(rows) == {"x:301", "x:302", "x:303"}
    assert rows["x:301"]["metadata"]["subject_voice"] is True
    assert rows["x:301"]["metadata"]["window_role"] == "context"
    assert not rows["x:303"]["metadata"].get("subject_voice")


def test_transcript_uses_its_own_videos_date_but_undated_comments_do_not(monkeypatch, tmp_path):
    def recorded(url, **kwargs):
        if url.endswith("/search"):
            return {"videos": [{"id": "abc123def45", "title": "Ria speaks about Acme",
                                "upload_date": "20261127", "channel": {"title": "TownNews"}}]}
        if url.endswith("/transcript"):
            return {"transcript": [{"text": "Queremos una respuesta.", "speaker": "Ria"}]}
        if url.endswith("/comments"):
            return {"comments": [{"commentId": "U123", "text": "Acme forgot my town.",
                                  "author": {"handle": "luna"}}]}
        raise AssertionError(url)

    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(http, "get", recorded)
    monkeypatch.setattr(env, "get_config", lambda **kw: {
        "SCRAPECREATORS_API_KEY": "dummy-recording", "LAST30DAYS_DEFAULT_SEARCH": "youtube",
        "FROM_BROWSER": "off", "INCLUDE_SOURCES": "youtube_comments",
    })
    tita.main(["Acme", "--as-of", "2026-11-30", "--save-dir", str(tmp_path)])
    archive, = tmp_path.rglob("archive.jsonl")
    rows = list(map(json.loads, archive.read_text().splitlines()))
    segment, = [row for row in rows if row["contribution_type"] == "transcript"]
    assert segment["published_at"] == "2026-11-27"
    assert segment["metadata"]["date_basis"] == "video_publication"
    assert segment["metadata"]["window_role"] == "current"
    assert not any(row["contribution_type"] == "comment" for row in rows)


def test_unspaced_subject_name_is_recognized_in_chinese_prose(monkeypatch, tmp_path):
    rows, _ = research(monkeypatch, tmp_path, "小米", [
        post(401, "我联系了小米客服，他们同意给我退款。", "2026-11-30"),
        post(402, "这部手机的镜头真棒。", "2026-11-30"),
    ])
    assert set(rows) == {"x:401"}


def test_current_assessment_keeps_quoted_words_as_context(monkeypatch, tmp_path):
    quote = post(502, "At Northwind this policy worked for us.", "2026-11-27")
    quote["referenced_tweets"] = [{"type": "quoted", "id": "501"}]
    rows, _ = research(monkeypatch, tmp_path, "Northwind", [
        post(501, "Everyone should get the same schedule.", "2026-05-01"), quote,
    ])
    assert set(rows) == {"x:501", "x:502"}
    assert rows["x:501"]["metadata"]["window_role"] == "context"
    assert rows["x:502"]["metadata"]["quoted_id"] == "x:501"


def test_review_resolves_thread_drift_and_alias_before_one_publication(monkeypatch, tmp_path, capsys):
    from tempfile import gettempdir
    import tita_review

    posts = [
        post(601, "Our new Northwind plan is called Brisa.", "2026-10-01"),
        post(602, "¿Podemos mantener el plan viejo?", "2026-11-14", parent=601),
        post(603, "Cambio de tema: ¿quién ganó el partido?", "2026-11-15", parent=602),
        dict(post(604, "¡Ganó el equipo de casa!", "2026-11-16", parent=603), conversation_id="601"),
        post(605, "Brisa nos funciona mejor de noche.", "2026-11-17"),
        post(606, "Northwind arregló mi pedido.", "2026-11-18", parent=604),
        post(607, "Brisa nunca funcionaba.", "2025-05-19"),
        post(608, "RT Brisa nunca funcionaba.", "2026-11-20", repost=607),
    ]
    recorded_x(monkeypatch, posts)
    tita.main(["Northwind", "--as-of", "2026-11-30", "--save-dir", str(tmp_path), "--prepare-review"])
    capture = Path(capsys.readouterr().out.strip())
    assert capture.parent.resolve() == Path(gettempdir()).resolve()
    assert not (capture.stat().st_mode & 0o077)
    assert not list(tmp_path.iterdir())
    bundle = json.loads(capture.read_text())
    assert "x:604" in bundle["proposed"] and "x:605" not in bundle["proposed"]
    assert "Brisa nos funciona" in capture.read_text()
    decisions = tmp_path / "decisions.json"
    decisions.write_text(json.dumps({"capture": bundle["capture"], "include": {
        "x:605": "The announcement in x:601 identifies the plan as Brisa.",
        "x:608": "Shared again."
    }, "exclude": {"x:603": "This conversation changes to a sports result."}}))
    old = decisions.read_bytes()
    monkeypatch.setattr(http, "get", lambda *args, **kwargs: pytest.fail("second fetch"))
    assert tita_review.main([str(capture), str(decisions)]) == 0
    assert not capture.exists() and decisions.read_bytes() == old
    archive, = tmp_path.rglob("archive.jsonl")
    rows = {row["id"]: row for row in map(json.loads, archive.read_text().splitlines())}
    assert set(rows) == {"x:601", "x:602", "x:605", "x:606"}
    assert rows["x:605"]["metadata"]["attribution"]
    assert rows["x:601"]["metadata"]["window_role"] == "context"
    brief = archive.with_name("brief.md").read_text()
    assert "Brisa nos funciona" in brief and "ganó el partido" not in brief
    assert "x" in brief and "2026-11-30" in brief
    assert sorted(p.name for p in archive.parent.iterdir()) == ["archive.jsonl", "brief.md"]


def test_invalid_review_can_be_retried_or_discarded_without_removing_the_decisions(monkeypatch, tmp_path, capsys):
    import tita_review

    recorded_x(monkeypatch, [post(701, "Northwind refunded my order.", "2026-11-29")])
    tita.main(["Northwind", "--as-of", "2026-11-30", "--save-dir", str(tmp_path), "--prepare-review"])
    capture = Path(capsys.readouterr().out.strip())
    decisions = tmp_path / "keep.json"
    decisions.write_text(json.dumps({"capture": capture.name, "include": {"x:999": "Unknown ID"}}))
    with pytest.raises(SystemExit):
        tita_review.main([str(capture), str(decisions)])
    assert capture.exists() and not list(tmp_path.rglob("brief.md"))
    with pytest.raises(SystemExit):
        tita_review.main([str(decisions), "--discard"])
    assert tita_review.main([str(capture), "--discard"]) == 0
    assert not capture.exists() and decisions.exists()

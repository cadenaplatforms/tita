"""Public attribution in the saved archive from ordinary offline research runs."""
import json
import sys
from pathlib import Path

from lib import env, fetch_memo, http

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tita/scripts"))
import tita


def run_hn(monkeypatch, dest, comments, as_of="2026-11-30", reports=()):
    story = {"objectID": "42", "title": "Ask HN: How is Acme handling the rollout?",
             "author": "questioner", "points": 50, "num_comments": len(comments),
             "created_at": "2026-11-25T12:00:00Z", "created_at_i": 1795608000}
    nodes = [dict(id=i, author=name, text=body, parent_id=42, created_at=story["created_at"])
             for i, name, body in comments]

    def request(method, url, **kwargs):
        if "hn.algolia.com/api/v1/search" in url:
            return {"hits": [story]}
        if "hn.algolia.com/api/v1/items/42" in url:
            return dict(story, children=nodes)
        if "firebaseio.com" in url:
            return {"kids": [node["id"] for node in nodes]}
        raise AssertionError(url)

    monkeypatch.setattr(http, "request", request)
    monkeypatch.setattr(http.urllib.request, "urlopen", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("network")))
    sources = "hackernews"
    bin_dir = dest / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    if reports:
        cli = bin_dir / "news-rss-pp-cli"
        cli.write_text("#!/bin/sh\n/bin/cat <<'RESPONSE'\n" +
                       json.dumps({"items": reports}) + "\nRESPONSE\n")
        cli.chmod(0o755)
        sources += ",news_rss"
    monkeypatch.setattr(env, "get_config", lambda **kw: {"LAST30DAYS_DEFAULT_SEARCH": sources, "FROM_BROWSER": "off"})
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("HOME", str(dest))
    monkeypatch.setenv("LAST30DAYS_CONFIG_DIR", str(dest / "config"))
    fetch_memo.reset()
    assert tita.main(["Acme", "--save-dir", str(dest), "--as-of", as_of]) == 0
    archive, = dest.rglob("archive.jsonl")
    return {row["id"]: row for line in archive.read_text().splitlines() if (row := json.loads(line))}


def test_affiliation_depends_on_the_speakers_own_statement(monkeypatch, tmp_path):
    rows = run_hn(monkeypatch, tmp_path, [
        (51, "press-office", "Speaking on behalf of Acme, we will honor existing orders."),
        (52, "inez", "I work at Acme. I had to wait for my own replacement."),
        (53, "outside", "My friend says I should work at Acme."),
        (54, "observer", "I work at Acme Tools. How is Acme handling this?"),
    ])
    official = rows["hackernews:51"]["metadata"]
    assert official["subject_voice"] and official["attribution"]["role"] == "spokesperson"
    employee = rows["hackernews:52"]["metadata"]
    assert not employee.get("subject_voice") and employee["attribution"]["affiliation"] == "Acme"
    assert employee["attribution"]["role"] == "employee"
    for i in (53, 54):
        assert rows[f"hackernews:{i}"]["metadata"]["attribution"]["role"] == "unknown"


def test_repeated_and_unidentified_accounts_across_overlapping_runs(monkeypatch, tmp_path):
    comments = [
        (51, "inez", "Acme put my package on the wrong train."),
        (52, "inez", "The replacement from Acme arrived today."),
        (53, None, "Acme delivered on time."),
        (54, None, "My replacement from Acme is still missing."),
    ]
    first = run_hn(monkeypatch, tmp_path / "first", comments)
    second = run_hn(monkeypatch, tmp_path / "second", comments, as_of="2026-12-01")
    assert first.keys() == second.keys()
    views = [first[f"hackernews:{i}"]["metadata"]["attribution"] for i in range(51, 55)]
    assert views[0]["speaker_key"] and views[0]["speaker_key"] == views[1]["speaker_key"]
    assert views[0]["origin_id"] == "hackernews:51"
    assert views[1]["origin_id"] == "hackernews:52"
    assert all(v["speaker"] is None and v["speaker_key"] is None for v in views[2:])


def test_repeated_quotes_and_added_assessments(monkeypatch, tmp_path):
    remark = "Acme promised to replace the broken wheel."
    rows = run_hn(monkeypatch, tmp_path, [
        (51, "sol", remark),
        (52, "riley", f'Sol wrote: “{remark}”'),
        (53, "casey", f'“{remark}” — Sol'),
        (54, "inez", f'Sol wrote: “{remark}” I think a repair would waste less metal.'),
    ])
    for i in (52, 53):
        view = rows[f"hackernews:{i}"]["metadata"]["attribution"]
        assert (view["relationship"], view["speaker"], view["origin_id"]) == (
            "repetition", "sol", "hackernews:51")
        assert view["words"] is None
    added = rows["hackernews:54"]["metadata"]["attribution"]
    assert added["relationship"] == "assessment" and added["origin_id"] == "hackernews:54"
    assert added["speaker"] == "inez" and added["words"] == "I think a repair would waste less metal."
    assert rows["hackernews:54"]["metadata"]["quoted_origin_id"] == "hackernews:51"


def test_reported_speakers_retain_roles_across_publications_and_social_quotes(monkeypatch, tmp_path):
    words = "Acme promised to replace the broken wheel."
    reports = [
        {"content": f'Acme customer Sol Cruz said, “{words}”', "author": "Ana Ruiz"},
        {"content": f'Acme customer Sol Cruz said, “{words}”', "author": "Richard Bae"},
        {"content": 'Acme spokesperson Mia Wu said, “We will honor all Acme orders.”', "author": "Ana Ruiz"},
    ]
    for i, report in enumerate(reports):
        report.update(url=f"https://gazette.example/story/{i}", publisher="Gazette",
                      published_at=f"2026-11-{22+i}", title="Acme repairs")
    rows = run_hn(monkeypatch, tmp_path, [(51, "reader", f'Sol Cruz wrote: “{words}”')], reports=reports)
    quotes = [r for r in rows.values() if r["contribution_type"] == "reported_quote"]
    assert len(quotes) == 3
    by_date = {q["published_at"]: q for q in quotes}
    first = by_date["2026-11-22"]
    original = first["metadata"]["attribution"]
    assert (original["speaker"], original["role"], original["relationship"]) == ("Sol Cruz", "customer", "reported")
    assert rows[first["parent_id"]]["author"] == "Ana Ruiz"
    for repeated in (by_date["2026-11-23"], rows["hackernews:51"]):
        view = repeated["metadata"]["attribution"]
        assert view["origin_id"] == first["id"] and view["speaker_key"] == original["speaker_key"]
        assert view["relationship"] == "repetition" and view["words"] is None
    assert by_date["2026-11-24"]["metadata"]["subject_voice"]


def test_native_quote_keeps_only_the_posters_added_words(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    from lib import x_envelope

    base = 1895556496036921344
    words = "Acme's replacement has not arrived."
    ids = [base, 1895556882299187172, 1895557347525308418, 1895558812042170861, 1895560934358016049]
    posts = [
        ("sol", words, None),
        ("river", "https://t.co/abc", ("quoted", base)),
        ("paz", f'Sol wrote: “{words}” My parcel arrived after a week.', ("quoted", base)),
        ("sky", "RT @river", ("retweeted", ids[1])),
        ("lo", '“Acme directed me to three different depots.” https://t.co/xyz', ("quoted", base - 50)),
    ]
    payload = []
    for i, (name, body, ref) in enumerate(posts):
        post = {"id": str(ids[i]), "text": body, "author_handle": name, "created_at": "2025-02-28"}
        if ref:
            post["referenced_tweets"] = [{"type": ref[0], "id": str(ref[1])}]
        payload.append(post)
    path = tmp_path / "x.json"
    path.write_text(json.dumps({
        "schema": x_envelope.SCHEMA, "provider": "x-native", "topic": "Acme", "status": "ok",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window": {"from": "2025-01-31", "to": "2025-03-02"}, "calls": [{"lane": "topic", "posts": payload}],
    }))
    monkeypatch.setattr(env, "get_config", lambda **kw: {"LAST30DAYS_DEFAULT_SEARCH": "x", "FROM_BROWSER": "off"})
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("LAST30DAYS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(http.urllib.request, "urlopen", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("network")))
    assert tita.main(["Acme", "--save-dir", str(tmp_path), "--as-of", "2025-03-02", "--x-posts", str(path)]) == 0
    archive, = tmp_path.rglob("archive.jsonl")
    rows = {ids.index(int(r["native_id"])): r["metadata"]["attribution"] for line in
            archive.read_text().splitlines() if (r := json.loads(line))}
    assert 3 not in rows  # A silent repost does not enter the research window.
    assert rows[1]["relationship"] == "repetition" and rows[1]["origin_id"] == f"x:{base}"
    assert rows[1]["words"] is None and rows[1]["speaker"] == "sol"
    assert rows[2]["speaker"] == "paz" and rows[2]["words"] == "My parcel arrived after a week."
    assert rows[4]["words"] is None and rows[4]["speaker"] is None


def test_self_identification_in_spanish_and_reported_speech(monkeypatch, tmp_path):
    rows = run_hn(monkeypatch, tmp_path, [
        (61, "oficina", "Hablo en nombre de Acme. Vamos a reponer los pedidos."),
        (62, "lucia", "Trabajo en Acme. Mi propia entrega llegó tarde."),
        (63, "eco", "Lucia dijo: «Trabajo en Acme. Mi propia entrega llegó tarde.»"),
        (64, "paz", "Según mi amiga, «Trabajo en Acme». No conozco la empresa."),
    ])
    assert rows["hackernews:61"]["metadata"]["attribution"]["role"] == "spokesperson"
    assert rows["hackernews:61"]["metadata"]["subject_voice"]
    assert rows["hackernews:62"]["metadata"]["attribution"]["role"] == "employee"
    echo = rows["hackernews:63"]["metadata"]["attribution"]
    assert echo["origin_id"] == "hackernews:62" and echo["speaker"] == "lucia" and echo["words"] is None
    assert rows["hackernews:64"]["metadata"]["attribution"]["affiliation"] is None


def test_news_and_accounts_quoting_the_retrieved_original_share_its_origin(monkeypatch, tmp_path):
    words = "Acme sent me the whole kit when I only needed two screws."
    report = {"content": f'Acme customer Sol said, “{words}” (https://news.ycombinator.com/item?id=71).',
              "author": "Ana Ruiz",
              "url": "https://gazette.example/repairs", "title": "Acme replacements",
              "publisher": "Gazette", "published_at": "2026-11-27"}
    rows = run_hn(monkeypatch, tmp_path, [
        (71, "sol", words),
        (72, "teo", f'Sol said: “{words}”'),
    ], reports=[report])
    quote, = [r for r in rows.values() if r["contribution_type"] == "reported_quote"]
    origin = rows["hackernews:71"]["metadata"]["attribution"]
    for r in (quote, rows["hackernews:72"]):
        view = r["metadata"]["attribution"]
        assert view["origin_id"] == "hackernews:71" and view["speaker_key"] == origin["speaker_key"]
        assert view["relationship"] == "repetition" and view["words"] is None
    assert origin["role"] == "customer"
    assert origin["role_source_id"] == quote["id"]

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
    ids = [base, 1895556882299187172, 1895557347525308418, 1895558812042170861, 1895560934358016049, 1895560934358016050]
    posts = [
        ("sol", words, None),
        ("river", f'Acme customer Sol told us: “{words}”', ("quoted", base)),
        ("paz", f'Sol wrote: “{words}” My parcel arrived after a week.', ("quoted", base)),
        ("sky", "RT @river", ("retweeted", ids[1])),
        ("lo", '“Acme directed me to three different depots.” https://t.co/xyz', ("quoted", base - 50)),
        ("ash", "https://t.co/abc", ("quoted", base)),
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
    assert rows[5]["relationship"] == "repetition" and rows[5]["speaker"] == "sol"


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


def test_social_reporting_credits_named_customer_and_preserves_posters_assessment(monkeypatch, tmp_path):
    from tests.test_tita_brief import finish
    quote = "Acme should refund me."
    assessment = "I checked the invoices and found an extra charge."
    rows = run_hn(monkeypatch, tmp_path, [
        (51, "LocalReporter", f'Ana said, “{quote}”'),
        (52, "SecondReporter", f'Acme customer Ana told us: “{quote}” {assessment}'),
        (53, "reader", 'Acme calls this "fast" shipping. My parcel took weeks.'),
        (54, "TownPaper", 'A customer said, “Acme canceled the appointment.”'),
        (55, "TownPaper", 'In 2018, Ana said, “Acme never called back.”'),
    ])
    reported = [row for row in rows.values() if row["author"] == "Ana"
                and row["metadata"]["attribution"]["words"] == quote]
    assert len(reported) == 1
    assert rows["hackernews:51"]["author"] == "LocalReporter"
    assert rows["hackernews:51"]["metadata"]["attribution"]["relationship"] == "repetition"
    assert rows["hackernews:52"]["metadata"]["attribution"]["words"] == assessment
    assert rows["hackernews:53"]["metadata"]["attribution"]["words"] == rows["hackernews:53"]["original_text"]
    assert rows["hackernews:54"]["metadata"]["attribution"]["speaker"] is None
    assert rows["hackernews:54"]["metadata"]["attribution"]["words"] is None
    assert rows["hackernews:55"]["metadata"]["attribution"]["words"] is None
    folder = next(tmp_path.rglob("brief.md")).parent
    def cite(cid, words):
        return finish(folder, [{"kind": "view", "summary": "Recorded view", "evidence": [
            {"id": cid, "quote": words}]}]).returncode
    assert cite("hackernews:51", quote) != 0
    assert cite("hackernews:52", quote) != 0
    assert cite("hackernews:52", assessment) == cite(reported[0]["id"], quote) == 0


def test_rss_spokesperson_and_signed_assessment_reach_finalizer_separately(monkeypatch, tmp_path):
    from tests.test_tita_brief import finish
    official = "The service will reopen."
    assessment = "I checked the invoices and found an extra charge."
    report = {"content": f'Acme spokesperson Jane Doe told us: “{official}” {assessment}',
              "author": "Jo", "url": "https://gazette.example/billing", "title": "Acme invoices",
              "publisher": "Gazette", "published_at": "2026-11-27"}
    rows = run_hn(monkeypatch, tmp_path, [], reports=[report])
    quote, = [row for row in rows.values() if row["contribution_type"] == "reported_quote"]
    assert quote["metadata"]["subject_voice"] and quote["metadata"]["attribution"]["role"] == "spokesperson"
    parent = rows[quote["parent_id"]]
    assert parent["metadata"]["attribution"]["words"] == assessment
    folder = next(tmp_path.rglob("brief.md")).parent
    def cite(cid, words):
        return finish(folder, [{"kind": "view", "summary": "Billing investigation", "evidence": [
            {"id": cid, "quote": words}]}]).returncode
    assert cite(parent["id"], official) != 0
    assert cite(quote["id"], official) != 0
    assert cite(parent["id"], assessment) == 0
    brief = (folder / "brief.md").read_text()
    assert assessment in brief.split("## Subject context")[0]
    assert official in brief.split("## Subject context")[1]


def test_reprinted_and_explicitly_dated_quotes_keep_their_earlier_provenance(monkeypatch, tmp_path):
    from tests.test_tita_brief import finish
    words = "Acme missed my installation."
    assessment = "I checked the invoices and found an extra charge."
    reports = [
        {"published_at": "2018-06-01", "content": f'Sol Ruiz said, “{words}”'},
        {"published_at": "2026-11-12", "content": f'In 2018, Sol Ruiz said, “{words}” {assessment}'},
        {"published_at": "2026-11-14", "content": 'In 2017, Sol Ruiz said, “Acme lost the boxes.”'},
        {"published_at": "2026-11-13", "content": 'Sol Ruiz said, “Acme lost the boxes.”'},
        {"published_at": "2026-11-15", "content": 'Sol Ruiz said, “Acme changed my order.”'},
    ]
    for i, report in enumerate(reports):
        report.update(author="Jo", url=f"https://gazette.example/history/{i}", title="Acme installations")
    rows = run_hn(monkeypatch, tmp_path, [
        (81, "reporter", 'In 2016, Sol Ruiz said, “Acme changed my order.”')], reports=reports)
    quotes = {row["published_at"]: row for row in rows.values() if row["contribution_type"] == "reported_quote"}
    assert set(quotes) >= {"2018-06-01", "2026-11-12", "2026-11-13", "2026-11-14", "2026-11-15"}
    older = quotes["2018-06-01"]
    assert older["metadata"]["window_role"] == "context" and older["parent_id"] in rows
    assert quotes["2026-11-12"]["metadata"]["attribution"]["origin_id"] == older["id"]
    assert quotes["2026-11-14"]["metadata"]["window_role"] == "context"
    folder = next(tmp_path.rglob("brief.md")).parent
    def cite(row, words):
        return finish(folder, [{"kind": "view", "summary": "One observation", "evidence": [
            {"id": row["id"], "quote": words}]}]).returncode
    for quote in quotes.values():
        assert cite(quote, quote["original_text"]) != 0
    assert cite(rows[quotes["2026-11-12"]["parent_id"]], assessment) == 0


def test_capitalized_roles_keep_the_named_speaker_and_origin(monkeypatch, tmp_path):
    words = "Acme charged me twice."
    rows = run_hn(monkeypatch, tmp_path, [
        (81, "reporter", f'Customer Sol said: “{words}”'),
        (82, "second", f'Sol said: “{words}”'),
        (83, "paper", 'Spokesperson Jane Doe said: “Acme was on the agenda.”'),
        (84, "clerk", 'Acme Spokesperson Jane Doe said: “We will refund Acme customers.”'),
        (85, "observer", 'Jo Customer said: “Acme is on time.”'),
    ])
    quotes = [row for row in rows.values() if row["contribution_type"] == "reported_quote"]
    repeated = [row for row in quotes if row["original_text"] == words]
    assert len(repeated) == 2
    assert {row["author"] for row in repeated} == {"Sol"}
    assert len({row["metadata"]["attribution"]["origin_id"] for row in repeated}) == 1
    assert {row["metadata"]["attribution"]["relationship"] for row in repeated} == {"reported", "repetition"}
    by_parent = {row["parent_id"]: row for row in quotes}
    assert by_parent["hackernews:81"]["metadata"]["attribution"]["role"] == "customer"
    assert by_parent["hackernews:83"]["author"] == "Jane Doe"
    assert by_parent["hackernews:83"]["metadata"]["attribution"]["role"] == "spokesperson"
    assert by_parent["hackernews:83"]["metadata"]["attribution"]["affiliation"] is None
    assert not by_parent["hackernews:83"]["metadata"].get("subject_voice")
    assert by_parent["hackernews:84"]["author"] == "Jane Doe"
    assert by_parent["hackernews:84"]["metadata"]["subject_voice"]
    assert by_parent["hackernews:85"]["author"] == "Jo Customer"

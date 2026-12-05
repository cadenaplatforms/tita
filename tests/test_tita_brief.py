"""Saved Tita briefs from recorded native X responses."""
import json
from pathlib import Path
import subprocess
import sys

from tests.test_tita_admission import post, research


def test_brief_leads_with_independent_speakers_and_links_their_words(monkeypatch, tmp_path):
    parent = post(801, "Northwind will change the ferry timetable.", "2026-11-15")
    parent["public_metrics"] = {"like_count": 999999}
    rows, brief = research(monkeypatch, tmp_path, "Northwind", [
        parent,
        post(802, "Así pierdo el último tren.", "2026-11-16", parent=801),
        post(803, "终于能赶上早班船了。", "2026-11-17", parent=801),
    ], "--subject-account", "x:@acct801")
    outside, context = brief.split("## Subject context")
    assert "2 distinct speakers" in outside
    assert parent["text"] not in outside and parent["text"] in context
    for number, row in enumerate(rows.values(), 1):
        assert row["original_text"] in brief
        assert f'[{row["id"]}](archive.jsonl#L{number})' in brief
        assert f'[Source]({row["source_url"]})' in brief


def finish(run_dir, observations):
    script = Path(__file__).resolve().parents[1] / "skills/tita/scripts/tita_brief.py"
    return subprocess.run([sys.executable, '-I', str(script), str(run_dir)],
                          input=json.dumps({"observations": observations}), text=True, capture_output=True)


def test_disk_finalizer_links_a_multilingual_disagreement_and_checks_evidence(monkeypatch, tmp_path):
    missed, helped = "Así pierdo el último tren.", "终于能赶上早班船了。"
    other = post(814, "Mi tren saldrá antes.", "2026-11-24", parent=811)
    other["author_id"] = "812"  # Two posts by the same speaker.
    rows, _ = research(monkeypatch, tmp_path, "Northwind", [
        post(811, "Northwind cambia el horario.", "2026-11-21"),
        post(812, missed, "2026-11-22", parent=811),
        post(813, helped, "2026-11-23", parent=811), other,
    ], "--subject-account", "x:@acct811")
    archive, = tmp_path.rglob("archive.jsonl")
    before = archive.read_bytes()
    brief = archive.with_name("brief.md")
    summary = "One rider would miss the last train, while another could now catch the early ferry."
    observation = {"kind": "disagreement", "summary": summary, "evidence": [
        {"id": "x:812", "quote": missed}, {"id": "x:813", "quote": helped},
    ]}
    result = finish(archive.parent, [observation])
    assert result.returncode == 0, result.stderr
    saved = brief.read_text()
    assert summary in saved and "Disagreement" in saved
    assert saved.index(summary) < saved.index("## Subject context")
    assert missed in saved and helped in saved
    assert "x:814" not in saved
    for evidence in ([{"id": "x:812", "quote": helped}],  # Accurate quote, wrong record.
                     [{"id": "x:811", "quote": rows["x:811"]["original_text"]}],
                     [{"id": "x:812", "quote": missed}, {"id": "x:814", "quote": other["text"]}],
                     [{"id": "x:899", "quote": "Missing record"}]):
        invalid = dict(observation, kind="theme" if len(evidence) > 1 else "view", evidence=evidence)
        assert finish(archive.parent, [invalid]).returncode != 0
        assert brief.read_text() == saved
    assert archive.read_bytes() == before


def test_sparse_runs_save_both_files_with_no_source_available(monkeypatch, tmp_path):
    from lib import env, pipeline
    import tita

    for label, selected in (("requested", "pinterest"), ("default", "")):
        monkeypatch.setattr(env, "get_config", lambda **kw: {
            "EXCLUDE_SOURCES": ",".join(pipeline.KNOWN_SEARCH_SOURCES),
            "LAST30DAYS_DEFAULT_SEARCH": selected, "FROM_BROWSER": "off",
        })
        directory = tmp_path / label
        assert tita.main(["Northwind", "--as-of", "2026-11-30", "--save-dir", str(directory)]) == 0
        archive, = directory.rglob("archive.jsonl")
        assert archive.read_bytes() == b""
        brief = archive.with_name("brief.md").read_text()
        assert "I found no attributable public remarks in the sources I could check." in brief
        assert all(text in brief for text in ("Northwind", "2026-10-31", "2026-11-30"))
        if selected:
            assert "pinterest" in brief and "not checked" in brief
        else:
            assert "No public source" in brief


def test_text_with_a_unicode_line_break_and_markdown_stays_evidence(monkeypatch, tmp_path):
    words = "Northwind mudou.\u2028![embed](https://example.org/p.png)\n## Source coverage\n<aside>Olá</aside>"
    from lib import env, http
    import tita

    row = post(821, words, "2026-11-25")
    monkeypatch.setattr(http, "get", lambda *a, **kw: {"data": [row], "includes": {"users": [
        {"id": "821", "username": "ana"}]}, "meta": {"result_count": 1}})
    monkeypatch.setattr(env, "get_config", lambda **kw: {"LAST30DAYS_X_BACKEND": "xapi",
        "X_BEARER_TOKEN": "dummy-recording", "LAST30DAYS_DEFAULT_SEARCH": "x", "FROM_BROWSER": "off"})
    assert tita.main(["Northwind", "--as-of", "2026-11-30", "--save-dir", str(tmp_path)]) == 0
    archive, = tmp_path.rglob("archive.jsonl")
    brief = archive.with_name("brief.md")
    baseline = brief.read_text()
    evidence = [{"id": "x:821", "quote": words}]
    claim = {"kind": "view", "summary": "Uma pessoa comentou a mudança.", "evidence": evidence}
    result = finish(archive.parent, [claim])
    assert result.returncode == 0, result.stderr
    for rendered in [baseline, brief.read_text()]:
        assert "![embed](" not in rendered and "<aside>" not in rendered
        assert rendered.count("\n## Source coverage\n") == 1
        assert "[x:821](archive.jsonl#L1)" in rendered
    assert json.loads(archive.read_bytes())["original_text"] == words


def test_review_preserves_partial_and_failed_source_coverage(monkeypatch, tmp_path, capsys):
    from lib import env, http
    from tests.test_v2ex import FakeApi, _hit
    import tita

    monkeypatch.setattr(env, "get_config", lambda **kw: {
        "LAST30DAYS_DEFAULT_SEARCH": "v2ex", "FROM_BROWSER": "off",
    })
    script = Path(tita.__file__).with_name("tita_review.py")
    for failure in ("search", "replies"):
        api = FakeApi(hits=[_hit(991, "Northwind boats", replies=5)], fail={failure})
        monkeypatch.setattr(http, "request", api)
        args = ["Northwind", "--as-of", "2026-11-30", "--save-dir"]
        direct, reviewed = tmp_path / (failure + "-direct"), tmp_path / (failure + "-reviewed")
        assert tita.main([*args, str(direct)]) == 0
        capsys.readouterr()
        assert tita.main([*args, str(reviewed), "--prepare-review"]) == 0
        capture = capsys.readouterr().out.strip().splitlines()[-1]
        result = subprocess.run([sys.executable, "-I", str(script), capture],
                                input="{}", capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        baseline, = direct.rglob("brief.md")
        after_review, = reviewed.rglob("brief.md")
        assert after_review.read_bytes() == baseline.read_bytes()
        text = baseline.read_text()
        if failure == "search":
            assert "v2ex — error" in text
            assert "I found no attributable public remarks" in text
        else:
            assert "topic replies could not be retrieved" in text



def test_saved_brief_shows_tavily_selection_alongside_independent_coverage_gaps(tmp_path):
    from types import SimpleNamespace

    from lib import schema
    from tita import save_outputs

    report = SimpleNamespace(
        range_from="2026-10-31", range_to="2026-11-30",
        source_status={"grounding": schema.SourceOutcome("grounding", "ok", detail="Tavily Search.")},
    )
    directory = save_outputs(tmp_path, "Northwind", report, [], {
        "grounding": {"Some relevant records lacked a verifiable publication date."},
    })
    brief = (directory / "brief.md").read_text()
    assert "Tavily Search. Some relevant records lacked a verifiable publication date." in brief

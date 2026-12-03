"""Acceptance at the release-installed Skill command and its two saved files."""
import json
import re
import subprocess
import sys
from pathlib import Path


FIXTURES = Path(__file__).resolve().parent / "fixtures"
LOW = ("naaa, otra vez? 😩\n  ¿y quienes salimos del cierre? "
       "Anoté el horario viejo al lado de la caja porque desde el muelle todavía se ve el cartel anterior. "
       "Si justo se retrasa el relevo, tengo que cruzar corriendo hasta el embarcadero con la mochila y la bici. "
       "¿Ya avisaron en la parada de la otra orilla, o me entero recién cuando llegue?  ")
SUMMARY = "Luz would miss the last train, while Sam says the earlier sailing works for a night shift."
DISAGREEMENT = {"kind": "disagreement", "summary": SUMMARY, "evidence": [
    {"id": "x:102", "quote": "Con ese horario pierdo el último tren."},
    {"id": "hackernews:201", "quote": "The earlier last ferry gets me home before my night shift."},
]}


def command(directory, *args, data=None):
    env = {
        "PATH": str(directory / "empty-bin"), "HOME": str(directory), "TMPDIR": str(directory),
        "LAST30DAYS_ENGINE": "python", "LAST30DAYS_SKIP_KEYCHAIN": "1",
        "LAST30DAYS_CONFIG_DIR": str(directory / "config"),
        "LAST30DAYS_CACHE_DIR": str(directory / "cache"), "FROM_BROWSER": "off",
        "LAST30DAYS_DEFAULT_SEARCH": "x,hackernews", "LAST30DAYS_X_BACKEND": "xapi",
        "X_BEARER_TOKEN": "dummy-acceptance-recording",
    }

    result = subprocess.run([sys.executable, "-I", "-B", *map(str, args)], cwd=directory, env=env,
                            input=json.dumps(data) if data is not None else None,
                            capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout.strip().splitlines()


def installed_run(packaged_skill, directory, as_of, *, sparse=False):
    _, inherited, _ = packaged_skill
    scripts = inherited.parent / "tita/scripts"
    recording = FIXTURES / ("tita_sparse_responses.json" if sparse else "tita_mixed_responses.json")
    capture = Path(command(directory, FIXTURES / "tita_replay.py", recording, scripts / "tita.py",
                           "Northwind", "--as-of", as_of, "--save-dir", directory,
                           "--identity-anchor", "ferry", "--subject-account", "x:@northwindferry",
                           "--prepare-review")[-1])
    staged = json.loads(capture.read_text())
    decisions = {}
    if not sparse:
        assert "x:105" in {row["id"] for row in staged["candidates"]}
        assert "x:105" not in staged["proposed"] and "x:106" in staged["proposed"]
        decisions = {"capture": capture.name, "exclude": {
            "x:106": "This reply changes the subject to a school art prize for a model yacht.",
        }}
    brief, archive = map(Path, command(directory, scripts / "tita_review.py", capture, data=decisions))
    assert not capture.exists() and brief.parent == archive.parent
    plan = {"observations": [] if sparse else [DISAGREEMENT]}
    command(directory, scripts / "tita_brief.py", brief.parent, data=plan)
    return brief.parent


def test_release_install_exposes_both_skill_commands(packaged_skill):
    checkout, inherited, _ = packaged_skill
    discovered = {re.search(r"^name: (.+)$", path.read_text(), re.MULTILINE)[1]
                  for path in inherited.parent.glob("*/SKILL.md")}
    assert discovered == {"tita", "last30days"}
    assert {p.name for p in (checkout / "dist").glob("*.skill")} == {
        "tita.skill", "last30days.skill",
    }


def test_installed_mixed_conversation_resolves_every_quote_and_keeps_unquoted_reply(packaged_skill, tmp_path):
    run = installed_run(packaged_skill, tmp_path, "2026-11-30")
    brief = (run / "brief.md").read_text()
    rows = [json.loads(line) for line in (run / "archive.jsonl").read_text().splitlines()]
    by_id = {row["id"]: row for row in rows}

    observations, context = brief.split("## Subject context")
    assert SUMMARY in observations and "Disagreement" in observations
    assert "Northwind will move the last ferry" not in observations
    assert "Northwind will move the last ferry" in context
    assert "Current attributable outside speakers: 3." in brief
    assert "hackernews — ok" in brief and "x — ok" in brief
    assert "naaa" not in brief and "x:103" not in brief
    assert "x:104" not in brief and "x:105" not in by_id and "x:106" not in by_id
    assert by_id["x:104"]["metadata"]["attribution"]["origin_id"] == "x:102"
    assert by_id["x:104"]["metadata"]["attribution"]["relationship"] == "repetition"

    citations = re.findall(
        r'\*\*(.+?)\*\* — “(.+?)” \[([^]]+)\]\(archive\.jsonl#L(\d+)\) · \[Source\]\(([^)]+)\)', brief,
    )
    assert len(citations) == brief.count("(archive.jsonl#L") == 3
    expected = {
        "x:101": ("northwindferry", "https://x.com/northwindferry/status/101"),
        "x:102": ("luz", "https://x.com/luz/status/102"),
        "hackernews:201": ("sam", "https://news.ycombinator.com/item?id=201"),
    }
    assert {citation[2] for citation in citations} == set(expected)
    for speaker, quote, record_id, line, url in citations:
        row = rows[int(line) - 1]
        author, original_url = expected[record_id]
        assert row["id"] == record_id and row["author"] == author
        assert author in speaker and url == row["source_url"] == original_url
        assert quote == row["original_text"]

    # Recover this information from the archive even after the brief omitted it.
    reply = by_id["x:103"]
    assert reply["original_text"] == LOW and reply["score"] == 0
    assert reply["author"] == "sol" and reply["metadata"]["window_role"] == "current"
    parent = by_id[reply["parent_id"]]
    assert parent["id"] == "x:101" and parent["metadata"]["subject_voice"] is True
    assert parent["published_at"].startswith("2026-05-01")
    assert parent["metadata"]["window_role"] == "context"
    assert parent["score"] == 999999


def test_overlapping_installed_runs_keep_stable_contribution_ids(packaged_skill, tmp_path):
    paths = [installed_run(packaged_skill, tmp_path, day) for day in ("2026-11-30", "2026-12-02")]
    assert paths[0] != paths[1]
    for path in paths:
        rows = [json.loads(line) for line in (path / "archive.jsonl").read_text().splitlines()]
        sol, = (row for row in rows if row["author"] == "sol" and row["original_text"] == LOW)
        assert sol["id"] == "x:103"


def test_official_only_and_failed_source_survive_installed_finalizers(packaged_skill, tmp_path):
    path = installed_run(packaged_skill, tmp_path, "2026-11-30", sparse=True)
    brief = (path / "brief.md").read_text()
    official = json.loads((path / "archive.jsonl").read_text())
    assert official["author"] == "northwindferry" and official["metadata"]["subject_voice"] is True
    assert "I found no attributable public remarks in the sources I could check." in brief
    assert "x — ok" in brief and "hackernews — error" in brief
    assert "Current attributable outside speakers: 0." in brief


def test_inherited_command_still_renders_general_research(packaged_skill, tmp_path):
    _, inherited, _ = packaged_skill
    lines = command(tmp_path, FIXTURES / "tita_replay.py", FIXTURES / "tita_mixed_responses.json",
                    inherited / "scripts/last30days.py", "Northwind", "--search=x,hackernews",
                    "--as-of=2026-11-30", "--emit=compact", "--save-dir", tmp_path)
    compact = "\n".join(lines)
    assert "## Before you write the report" in compact
    assert "Northwind" in compact and "https://news.ycombinator.com/item?id=201" in compact
    assert not list(tmp_path.rglob("archive.jsonl"))

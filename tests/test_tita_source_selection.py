"""Tita's public research run follows the user's configured source choices."""
import sys
from pathlib import Path
from types import SimpleNamespace

from lib import env, pipeline, schema, source_capture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tita/scripts"))
import tita


def test_run_preserves_planner_defaults_and_reports_partial_coverage(monkeypatch, tmp_path):
    monkeypatch.setattr(env, "get_config", lambda: {"EXCLUDE_SOURCES": "telegram"})

    def research(*, requested_sources, config, **kwargs):
        assert requested_sources is None
        assert env.exclude_sources(config) >= {"corpus", "telegram"}
        source_capture.emit("youtube", "gap", "Comments were unavailable.")
        return SimpleNamespace(range_from="2026-10-01", range_to="2026-10-31",
                               source_status={"youtube": schema.SourceOutcome("youtube", "ok")})

    monkeypatch.setattr(pipeline, "run", research)
    tita.main(["Acme", "--save-dir", str(tmp_path)])
    brief, = tmp_path.rglob("brief.md")
    assert "Comments were unavailable." in brief.read_text()
    assert "partial" in brief.read_text()


def test_overlapping_paths_keep_native_quote_relation_and_available_provenance(monkeypatch, tmp_path):
    import json

    from contributions import Contribution

    def research(**kwargs):
        source_capture.emit("x", "post", Contribution(
            "x:42", "x", "quote_post", "Acme helped me.", native_id="42", author="sol",
            metadata={"quoted_id": "x:12"},
        ))
        source_capture.emit("x", "post", Contribution(
            "x:42", "x", "post", "Acme helped me. Quoting Ana: Interesting", native_id="42",
            published_at="2026-10-29", source_url="https://x.com/sol/status/42",
            source_link_kind="direct",
        ))
        return SimpleNamespace(range_from="2026-10-01", range_to="2026-10-31", source_status={})

    monkeypatch.setitem(tita.DECODERS, "x", lambda event, record, context: [record])
    monkeypatch.setattr(env, "get_config", lambda: {})
    monkeypatch.setattr(pipeline, "run", research)
    tita.main(["Acme", "--save-dir", str(tmp_path)])
    archive, = tmp_path.rglob("archive.jsonl")
    record = json.loads(archive.read_text())
    assert record["contribution_type"] == "quote_post"
    assert record["original_text"] == "Acme helped me."
    assert record["metadata"]["quoted_id"] == "x:12"
    assert record["author"] == "sol" and record["published_at"] == "2026-10-29"


def test_default_public_run_documents_configured_browser_only_coverage(monkeypatch, tmp_path):
    from lib import reddit_public

    def config():
        return {"FROM_BROWSER": "firefox", "BROWSER_CONSENT": "true", "REDDIT_BROWSER_CONSENT": "true",
                "REDDIT_FROM_BROWSER": "firefox", "LAST30DAYS_X_BACKEND": "bird",
                "EXCLUDE_SOURCES": ",".join(set(pipeline.KNOWN_SEARCH_SOURCES) - {"reddit", "x", "truthsocial"})}
    monkeypatch.setattr(env, "get_config", config)
    monkeypatch.setattr(reddit_public, "search_reddit_public", lambda *a, **kw: [])
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("LAST30DAYS_CONFIG_DIR", str(tmp_path / "config"))
    assert tita.main(["Acme", "--save-dir", str(tmp_path), "--as-of", "2026-11-30"]) == 0
    brief = next(tmp_path.rglob("brief.md")).read_text()
    for source in ("x", "truthsocial"):
        line, = [line for line in brief.splitlines() if line.startswith(f"- {source} —")]
        assert "(not checked)" in line and "browser session" in line
    reddit, = [line for line in brief.splitlines() if line.startswith("- reddit —")]
    assert "browser session" in reddit and "(not checked)" not in reddit


def test_declared_x_sidecar_coverage_respects_selection_refusals_and_host(monkeypatch, tmp_path):
    # Only the public config declaration is available. The sidecar is not installed.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("LAST30DAYS_CONFIG_DIR", str(tmp_path / "config"))
    for i, (extra, expected) in enumerate([
        ({}, True),
        ({"FROM_BROWSER": "off"}, False),
        ({"BROWSER_CONSENT": "false"}, False),
        ({"EXCLUDE_SOURCES": ",".join(pipeline.KNOWN_SEARCH_SOURCES)}, False),
        ({"LAST30DAYS_HOST": "grok-bot"}, False),
        ({"LAST30DAYS_X_BACKEND": "xapi"}, False),
    ]):
        config = {"AGENTCOOKIE": "on", "LAST30DAYS_X_BACKEND": "bird",
                  "EXCLUDE_SOURCES": ",".join(set(pipeline.KNOWN_SEARCH_SOURCES) - {"x"}), **extra}
        monkeypatch.setattr(env, "get_config", lambda: config.copy())
        directory = tmp_path / str(i)
        assert tita.main(["Acme", "--save-dir", str(directory), "--as-of", "2026-11-30"]) == 0
        brief = next(directory.rglob("brief.md")).read_text()
        assert ("browser session was not used for X" in brief) is expected
        if expected:
            assert "(not checked)" in brief and "truthsocial" not in brief

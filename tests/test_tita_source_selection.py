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

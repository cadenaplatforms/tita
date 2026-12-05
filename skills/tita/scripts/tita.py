"""Normal engine entry point for /tita."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
from uuid import uuid4

# Both Skills are installed as siblings under the Harness skills directory.
RUNTIME = Path(__file__).resolve().parent
sys.path[:0] = [str(RUNTIME), str(RUNTIME.parents[1] / "last30days" / "scripts")]
from last30days import resolve_requested_sources
from lib import dates, env, grounding, person, pipeline, schema, source_capture, x_envelope

from contributions import merge_observations
from tita_attribution import add_social_quotes
from tita_brief import render_brief
import tita_admission
import tita_forums
import tita_reddit
import tita_social
import tita_videos
import tita_web

DECODERS = {
    "reddit": tita_reddit.decode,
    **tita_forums.DECODERS,
    **tita_social.DECODERS,
    **tita_videos.DECODERS,
    **tita_web.DECODERS,
}


def save_outputs(directory, subject, report, records, gaps=None):
    directory.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix=".tita-", dir=directory))
    try:
        with (temp / "archive.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
            for row in records:
                stream.write(json.dumps(asdict(row), ensure_ascii=False) + "\n")
        (temp / "brief.md").write_text(render_brief(subject, report, records, gaps), encoding="utf-8")
        dest = directory / f"tita-{report.range_to}-{uuid4().hex}"
        temp.rename(dest)
        return dest
    finally:
        if temp.exists():
            shutil.rmtree(temp)


def record_browser_coverage(config, requested_sources, report, gaps):
    """Disclose configured discovery routes unavailable to this public run."""
    if env.x_policy(config).official_only or (config.get("FROM_BROWSER") or "").strip().lower() == "off":
        return
    missing = {}
    browser_selected = bool(env.cookie_extraction_browsers(config))
    # The X sidecar is separately configurable even with FROM_BROWSER unset.
    # Coverage needs only that declaration and the user's access policy.
    sidecar_selected = ((config.get("AGENTCOOKIE") or "").strip().lower() == "on"
                        and not env.cookie_access_denied(config))
    if (browser_selected or sidecar_selected) and env.x_backend_pin(config) in {"", "bird"}:
        missing["x"] = "The configured browser session was not used for X."
    if browser_selected and not env.is_truthsocial_available(config):
        missing["truthsocial"] = "The configured browser session was not used for Truth Social."
    if env.reddit_consent_state(config) == "granted" and config.get(env.REDDIT_FROM_BROWSER_VAR):
        missing["reddit"] = "The configured Reddit browser session was not used."
    excluded = env.exclude_sources(config)
    for source, detail in missing.items():
        if source in excluded or (requested_sources is not None and source not in requested_sources):
            continue
        outcome = report.source_status.get(source)
        if source != "reddit" and outcome and outcome.attempted:
            continue
        report.source_status.setdefault(source, schema.SourceOutcome(source, schema.SKIPPED_UNCONFIGURED,
                                                                     attempted=False))
        gaps.setdefault(source, set()).add(detail)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("subject", help="One named person or company")
    parser.add_argument("--save-dir", help="Parent directory for this run’s two outputs")
    parser.add_argument("--as-of", help="End of the research window (YYYY-MM-DD)")
    parser.add_argument("--x-posts", help="Validated public posts supplied by a host X lane")
    parser.add_argument("--web-backend", default="auto", choices=grounding.WEB_BACKEND_CHOICES,
                        help="General web search backend (auto prefers configured Tavily)")
    parser.add_argument("--person", action="store_true", help="Use the person identity gate")
    parser.add_argument("--identity-anchor", action="append", default=[], metavar="NAME",
                        help="A distinguishing organization, project or domain (repeatable)")
    parser.add_argument("--subject-account", action="append", default=[], metavar="PLATFORM:ACCOUNT",
                        type=tita_admission.subject_account,
                        help="Confirmed public handle or native account ID (repeatable)")
    parser.add_argument("--prepare-review", action="store_true",
                        help="Stage retrieved candidates privately for relevance review before saving")
    args = parser.parse_args(argv)
    subject = args.subject.strip()
    if not subject:
        parser.error("A person or company name is required")
    config = env.get_config()
    if args.web_backend == "tavily" and not config.get("TAVILY_API_KEY"):
        parser.error(grounding.TAVILY_KEY_REQUIRED)
    directory = env.resolve_memory_dir(args.save_dir)
    if not directory:
        parser.error("Tita needs a save directory for the brief and archive")
    records = {}
    tavily_rows = []
    gaps: dict[str, set[str]] = {}
    # The inherited engine can automatically attach a local document corpus.
    # Tita researches public contributions, even when private research is configured.
    excluded_sources = env.exclude_sources(config) | {"corpus"}
    config["EXCLUDE_SOURCES"] = ",".join(sorted(excluded_sources))
    if args.person:
        identity = person.PersonContext(full_name=subject)
        for anchor in args.identity_anchor:
            identity.add_anchor(anchor)
        config["_person"] = identity
    requested_sources = resolve_requested_sources(None, config)
    web_backend = args.web_backend
    if (
        web_backend == "auto"
        and config.get("TAVILY_API_KEY")
        and "grounding" not in excluded_sources
        and (requested_sources is None or "grounding" in requested_sources)
    ):
        web_backend = "tavily"

    def capture(platform, event, payload, context):
        if event == "gap":
            gaps.setdefault(platform, set()).add(payload)
            return
        if platform == "grounding" and event == "tavily_search":
            tavily_rows.extend(payload)
            return
        decoder = DECODERS.get(platform)
        if decoder is None:
            return
        for record in decoder(event, payload, context):
            old = records.get(record.id)
            records[record.id] = record if old is None else merge_observations(old, record)

    with source_capture.observe(capture):
        x_posts = None
        if args.x_posts:
            try:
                window = dates.get_date_range(30, as_of_date=args.as_of)
                x_posts = x_envelope.read(args.x_posts, window, subject)
            except x_envelope.EnvelopeContractError as exc:
                parser.error(str(exc))
        try:
            report = pipeline.run(topic=subject, config=config, depth="default",
                                  requested_sources=requested_sources, as_of_date=args.as_of, x_posts=x_posts,
                                  web_backend=web_backend)
        except pipeline.NoSourceAvailable:
            start, end = dates.get_date_range(30, as_of_date=args.as_of)
            skipped = {source: schema.SourceOutcome(source, schema.SKIPPED_UNCONFIGURED, attempted=False)
                       for source in requested_sources or ()}
            report = SimpleNamespace(range_from=start, range_to=end, source_status=skipped)
    for record in tita_web.tavily_passages(
        tavily_rows, (report.range_from, report.range_to), allow_reddit="reddit" not in excluded_sources,
    ):
        old = records.get(record.id)
        records[record.id] = record if old is None else merge_observations(old, record)
    record_browser_coverage(config, requested_sources, report, gaps)
    for source in requested_sources or ():
        if source not in report.source_status:
            report.source_status[source] = schema.SourceOutcome(source, schema.PARTIAL, attempted=False)
            gaps.setdefault(source, set()).add("The run recorded no retrieval outcome for this requested source.")
    add_social_quotes(records)
    identity = dict(anchors=args.identity_anchor, person=args.person, accounts=args.subject_account)
    if args.prepare_review:
        from tita_review import prepare

        print(prepare(Path(directory), subject, report, records, gaps, identity))
        return 0
    return finish_run(Path(directory), subject, report, records, gaps, identity)


def finish_run(directory, subject, report, records, gaps, identity, *, include=frozenset(), exclude=frozenset()):
    admitted = tita_admission.admit(subject, report, records, gaps, **identity,
                                    include=include, exclude=exclude)
    for platform in gaps:
        status = report.source_status.setdefault(platform, schema.SourceOutcome(platform, schema.PARTIAL))
        if status.state in {"ok", schema.NO_RESULTS}:
            status.state = schema.PARTIAL
    dest = save_outputs(Path(directory), subject, report, admitted, gaps)
    print(dest / "brief.md")
    print(dest / "archive.jsonl")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

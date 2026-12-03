"""Normal engine entry point for /tita."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import shutil
import sys
import tempfile
from uuid import uuid4

# Both Skills are installed as siblings under the Harness skills directory.
RUNTIME = Path(__file__).resolve().parent
sys.path[:0] = [str(RUNTIME), str(RUNTIME.parents[1] / "last30days" / "scripts")]
from last30days import resolve_requested_sources
from lib import dates, env, person, pipeline, schema, source_capture, x_envelope

from contributions import merge_observations
from tita_attribution import attribute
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


def render_brief(subject, report, records):
    lines = [f"# What people are saying about {subject}", "",
             f"{report.range_from} through {report.range_to}", ""]
    observations = sorted(enumerate(records, 1), key=lambda pair: (
        pair[1].contribution_type == "post", -(pair[1].score or 0), pair[1].id))
    quoted = 0
    for number, record in observations:
        if record.metadata.get("window_role") == "context" or not record.author or not record.source_url:
            continue
        lines += [f"**{record.author}** wrote “{record.original_text}”",
                  f"[{record.id}](archive.jsonl#L{number}) · [Source]({record.source_url})", ""]
        quoted += 1
        if quoted == 3:
            break
    if not quoted:
        lines.extend(["I found no attributable public remarks in the sources I could check.", ""])
    lines += ["## Source coverage", ""]
    for source, status in sorted(report.source_status.items()):
        lines.append(f"- {source} — {status.state}" + (f" ({status.detail})" if status.detail else ""))
    return "\n".join(lines) + "\n"


def save_outputs(directory, subject, report, records):
    attribute(records, subject)
    directory.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix=".tita-", dir=directory))
    try:
        with (temp / "archive.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
            for row in records:
                stream.write(json.dumps(asdict(row), ensure_ascii=False) + "\n")
        (temp / "brief.md").write_text(render_brief(subject, report, records), encoding="utf-8")
        dest = directory / f"tita-{report.range_to}-{uuid4().hex}"
        temp.rename(dest)
        return dest
    finally:
        if temp.exists():
            shutil.rmtree(temp)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("subject", help="One named person or company")
    parser.add_argument("--save-dir", help="Parent directory for this run’s two outputs")
    parser.add_argument("--as-of", help="End of the research window (YYYY-MM-DD)")
    parser.add_argument("--x-posts", help="Validated public posts supplied by a host X lane")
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
    directory = env.resolve_memory_dir(args.save_dir)
    if not directory:
        parser.error("Tita needs a save directory for the brief and archive")
    records = {}
    gaps: dict[str, set[str]] = {}
    config = env.get_config()
    # The inherited engine can automatically attach a local document corpus.
    # Tita researches public contributions, even when private research is configured.
    config["EXCLUDE_SOURCES"] = ",".join(sorted(env.exclude_sources(config) | {"corpus"}))
    if args.person:
        identity = person.PersonContext(full_name=subject)
        for anchor in args.identity_anchor:
            identity.add_anchor(anchor)
        config["_person"] = identity
    requested_sources = resolve_requested_sources(None, config)

    def capture(platform, event, payload, context):
        if event == "gap":
            gaps.setdefault(platform, set()).add(payload)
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
        report = pipeline.run(topic=subject, config=config, depth="default",
                              requested_sources=requested_sources, as_of_date=args.as_of, x_posts=x_posts)
    identity = dict(anchors=args.identity_anchor, person=args.person, accounts=args.subject_account)
    if args.prepare_review:
        from tita_review import prepare

        print(prepare(Path(directory), subject, report, records, gaps, identity))
        return 0
    return finish_run(Path(directory), subject, report, records, gaps, identity)


def finish_run(directory, subject, report, records, gaps, identity, *, include=frozenset(), exclude=frozenset()):
    admitted = tita_admission.admit(subject, report, records, gaps, **identity,
                                    include=include, exclude=exclude)
    for platform, reasons in gaps.items():
        status = report.source_status.setdefault(platform, schema.SourceOutcome(platform, schema.PARTIAL))
        if status.state in {"ok", schema.NO_RESULTS}:
            status.state = schema.PARTIAL
        status.detail = " ".join(filter(None, [status.detail, *sorted(reasons)]))
    dest = save_outputs(Path(directory), subject, report, admitted)
    print(dest / "brief.md")
    print(dest / "archive.jsonl")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

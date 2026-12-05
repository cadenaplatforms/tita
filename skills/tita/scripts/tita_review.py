"""Review Tita's captured evidence and publish through the normal offline save path."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace

# Isolated Python omits the script directory from its import path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tita
from contributions import Contribution
from lib import schema
from tita_admission import admit


def prepare(directory, subject, report, records, gaps, identity):
    plan = getattr(report, "query_plan", None)
    identity = dict(identity, anchors=identity["anchors"] or getattr(plan, "person_identity_anchors", []),
                    person=identity["person"] or getattr(plan, "person_run", False))
    # Serialize the capture before admission annotates the records. The preview
    # is advisory; reviewed and unreviewed runs use the same admission function.
    candidates = [asdict(row) for row in records.values()]
    proposed = admit(subject, report, records, {}, **identity)
    state = {key: {"source": outcome.source, "state": outcome.state,
                   "attempted": outcome.attempted, "items_returned": outcome.items_returned,
                   "lane_failure_state": outcome.lane_failure_state,
                   "detail": outcome.detail}
             for key, outcome in report.source_status.items()}
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False,
                                     prefix="tita-review-", suffix=".json") as output:
        path = Path(output.name)
        try:
            json.dump({"capture": path.name, "subject": subject, "identity": identity,
                       "directory": str(directory.resolve()), "range_from": report.range_from,
                       "range_to": report.range_to, "source_status": state,
                       "gaps": {key: sorted(values) for key, values in gaps.items()},
                       "proposed": {row.id: row.metadata["window_role"] for row in proposed},
                       "candidates": candidates}, output, ensure_ascii=False, indent=2)
        except BaseException:
            output.close()
            path.unlink(missing_ok=True)
            raise
    return path


def _read_capture(path):
    if (path.parent.resolve() != Path(tempfile.gettempdir()).resolve()
            or not re.fullmatch(r"tita-review-[a-z0-9_]{8}\.json", path.name)
            or path.is_symlink() or not path.is_file()):
        raise ValueError("expected the private capture path printed by --prepare-review")
    bundle = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(bundle, dict) or bundle.get("capture") != path.name:
        raise ValueError("capture does not match its temporary filename")
    return bundle


def _decisions(raw, bundle, records):
    if not isinstance(raw, dict) or raw.keys() - {"capture", "include", "exclude"}:
        raise ValueError("decisions must contain only capture, include and exclude")
    if raw and raw.get("capture") != bundle["capture"]:
        raise ValueError("decisions refer to a different capture")
    include, exclude = raw.get("include", {}), raw.get("exclude", {})
    for choices in (include, exclude):
        if (not isinstance(choices, dict) or choices.keys() - records.keys()
                or not all(isinstance(reason, str) and reason.strip() for reason in choices.values())):
            raise ValueError("each decision needs an existing contribution ID and a nonempty rationale")
    if include.keys() & exclude.keys():
        raise ValueError("a contribution cannot be both included and excluded")
    return include, exclude


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("decisions", nargs="?", type=Path, help="Read JSON from this file or from stdin")
    parser.add_argument("--discard", action="store_true", help="Discard this temporary capture")
    args = parser.parse_args(argv)
    path = args.capture
    try:
        bundle = _read_capture(path)
        if args.discard:
            if args.decisions:
                parser.error("--discard takes only the capture path")
            path.unlink()
            return 0
        records = {data["id"]: Contribution(**data) for data in bundle["candidates"]}
        raw = json.loads(args.decisions.read_text(encoding="utf-8")) if args.decisions else json.load(sys.stdin)
        include, exclude = _decisions(raw, bundle, records)
        for key, reason in include.items():
            records[key].metadata["relevance_evidence"] = reason
        report = SimpleNamespace(range_from=bundle["range_from"], range_to=bundle["range_to"],
                                 source_status={key: schema.SourceOutcome(**outcome)
                                                for key, outcome in bundle["source_status"].items()})
        gaps = {key: set(values) for key, values in bundle["gaps"].items()}
        # One caller owns publication. Recover the input on normal failures.
        with tempfile.TemporaryDirectory(prefix="tita-publish-") as scratch:
            claimed = Path(scratch) / path.name
            path.rename(claimed)
            try:
                return tita.finish_run(Path(bundle["directory"]), bundle["subject"], report, records,
                                       gaps, bundle["identity"], include=set(include), exclude=set(exclude))
            except BaseException:
                claimed.rename(path)
                raise
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())

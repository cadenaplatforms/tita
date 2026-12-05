"""Build a citation-linked conversation brief from the same records written to JSONL."""
import argparse
import html
import json
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import quote as urlquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contributions import Contribution


NO_REMARKS = "I found no attributable public remarks in the sources I could check."
FINDINGS = "## Retrieved observations"
CONTEXT = "## Subject context"
COVERAGE = "## Source coverage"


def _plain(value):
    """Keep external content on one line and inert in a Markdown paragraph."""
    value = " ".join(value.split())
    value = html.escape(value, quote=False)
    value = re.sub(r"([\\`*\[\]|~])", r"\\\1", value)
    return re.sub(r"(?<!\w)_|_(?!\w)", r"\\_", value)


def _destination(url):
    if not url or url != url.strip() or "\\" in url or any(ord(c) < 32 for c in url):
        return None
    try:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
            return None
    except ValueError:
        return None
    encoded = urlquote(url, safe=":/?#@!$&'+,;=%-._~")
    return html.escape(encoded, quote=False)


def _quotable(row):
    attr = row.metadata["attribution"]
    return (attr["origin_id"] == row.id and attr["speaker"] and attr["speaker_key"]
            and attr["relationship"] in {"original", "assessment", "reported"}
            and attr["words"] and attr["words"].strip() and attr["words"] in row.original_text
            and _destination(row.source_url))


def _outside(row):
    return (_quotable(row) and row.metadata.get("window_role") == "current"
            and not row.metadata.get("subject_voice")
            and not row.metadata.get("subject_identity_unconfirmed"))


def _excerpt(row):
    words = row.metadata["attribution"]["words"].strip()
    if len(words) <= 280:
        return words
    return words[:280].rsplit(" ", 1)[0].rstrip() or words[:280]


def _citation(number, row, quote):
    attr = row.metadata["attribution"]
    speaker = _plain(attr["speaker"])
    role = attr["role"]
    if role != "unknown":
        affiliation = f", {_plain(attr['affiliation'])}" if attr["affiliation"] else ""
        speaker += f" ({_plain(role)}{affiliation})"
    link = "Parent source" if row.source_link_kind == "parent" else "Source"
    qualifier = " (source excerpt)" if row.partial else ""
    return (f'**{speaker}** — “{_plain(quote)}”{qualifier} '
            f'[{_plain(row.id)}](archive.jsonl#L{number}) · [{link}]({_destination(row.source_url)})')


def _sample(eligible):
    # Give each speaker one slot. Prefer direct replies, then the best signal
    # for choosing an example within that class. Votes never count as voices.
    seen = set()
    for number, row in sorted(eligible, key=lambda pair: (
            pair[1].contribution_type not in {"comment", "reply"},
            -(pair[1].score or 0), pair[1].id)):
        key = row.metadata["attribution"]["speaker_key"]
        if key not in seen:
            yield number, row
            seen.add(key)
        if len(seen) >= 3:
            return


def render_brief(subject, report, records, gaps=None):
    indexed = list(enumerate(records, 1))
    eligible = [(n, row) for n, row in indexed if _outside(row)]
    count = len({row.metadata["attribution"]["speaker_key"] for _, row in eligible})
    lines = [f"# What people are saying about {_plain(subject)}", "",
             f"{report.range_from} through {report.range_to}", "", FINDINGS, ""]
    if count:
        lines.append("One speaker’s view in the retrieved conversation." if count == 1 else
                     f"The retrieved conversation includes {count} distinct speakers.")
        lines.append("")
        for number, row in _sample(eligible):
            lines.extend([_citation(number, row, _excerpt(row)), ""])
    else:
        lines.extend([NO_REMARKS, ""])

    official = [(n, row) for n, row in indexed if row.metadata.get("subject_voice") and _quotable(row)]
    if official:
        lines.extend([CONTEXT, ""])
        for number, row in official[:2]:
            remark_date = str(row.metadata.get("quoted_year") or row.published_at or "Date unknown")
            lines.extend([f"{_plain(remark_date)} · {_citation(number, row, _excerpt(row))}", ""])

    lines.extend([COVERAGE, ""])
    lines.append(f"Archived contributions: {len(records)}. Current attributable outside speakers: {count}.")
    lines.append("")
    current = [row for row in records if row.metadata.get("window_role") == "current"
               and not row.metadata.get("subject_voice") and
               row.metadata["attribution"]["relationship"] in {"original", "reported", "assessment"}]
    if any(not row.metadata["attribution"]["speaker_key"] for row in current):
        lines.extend(["Some current remarks had no identifiable speaker.", ""])
    if any(not _destination(row.source_url) for row in current):
        lines.extend(["Some current remarks lacked a usable public source link.", ""])
    if not report.source_status:
        lines.append("No public source checks were recorded.")
    for source, status in sorted(report.source_status.items()):
        state = _plain(status.state)
        if not status.attempted:
            state += " (not checked)"
        elif status.lane_failure_state and status.lane_failure_state != status.state:
            state += f" ({_plain(status.lane_failure_state)})"
        notes = sorted((gaps or {}).get(source, ()))
        if status.detail and status.detail.startswith("Tavily Search"):
            notes.insert(0, status.detail)
        detail = " ".join(_plain(note) for note in notes)
        lines.append(f"- {_plain(source)} — {state}" + (f". {detail}" if detail else ""))
    return "\n".join(lines) + "\n"


def _findings(plan, records):
    labels = {"view": "Individual view", "theme": "Recurring theme", "disagreement": "Disagreement"}
    indexed = {row.id: (n, row) for n, row in enumerate(records, 1) if _outside(row)}
    if not isinstance(plan, dict) or not isinstance(plan.get("observations"), list):
        raise ValueError("Expected an observations array.")
    observations = plan["observations"]
    if not indexed and not observations:
        return NO_REMARKS
    if not observations:
        raise ValueError("Include an observation for the attributable remarks.")
    lines = []
    for item in observations:
        if not isinstance(item, dict) or not isinstance(item.get("kind"), str) or item["kind"] not in labels:
            raise ValueError("Use view, theme, or disagreement for each observation.")
        summary, evidence = item.get("summary"), item.get("evidence")
        if not isinstance(summary, str) or not summary.strip() or not isinstance(evidence, list) or not evidence:
            raise ValueError("Each observation needs a summary and supporting evidence.")
        lines.append(f'**{labels[item["kind"]]}** · {_plain(summary)}')
        lines.append("")
        speakers, origins = set(), set()
        for citation in evidence:
            if not isinstance(citation, dict) or not isinstance(citation.get("id"), str) or citation["id"] not in indexed:
                raise ValueError("Cite a current, attributable outside remark with a public source.")
            number, row = indexed[citation["id"]]
            attr = row.metadata["attribution"]
            quote = citation.get("quote")
            if not isinstance(quote, str) or not quote.strip() or quote not in attr["words"]:
                raise ValueError("Quote an exact substring of this record’s attributable words.")
            if attr["origin_id"] in origins:
                raise ValueError("Each observation must cite each originating record only once.")
            speakers.add(attr["speaker_key"])
            origins.add(attr["origin_id"])
            lines.append(f"- {_citation(number, row, quote)}")
        if item["kind"] == "view" and len(speakers) != 1:
            raise ValueError("An individual view belongs to one speaker.")
        if item["kind"] != "view" and len(speakers) < 2:
            raise ValueError("A theme or disagreement needs independent speakers.")
        lines.append("")
    return "\n".join(lines).strip()


def finish(directory, plan):
    with (directory / "archive.jsonl").open(encoding="utf-8") as archive:
        records = [Contribution(**json.loads(line)) for line in archive]
    findings = _findings(plan, records)
    brief = directory / "brief.md"
    saved = brief.read_text(encoding="utf-8")
    header, marker, remainder = saved.partition("\n" + FINDINGS + "\n")
    sections = re.split(r"\n(## Subject context|## Source coverage)\n", remainder, maxsplit=1)
    if not marker or len(sections) != 3:
        raise ValueError("Expected the brief and archive from the same Tita run.")
    text = f"{header}{marker}\n{findings}\n\n{sections[1]}\n{sections[2]}"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as output:
        target = Path(output.name)
        try:
            output.write(text)
            output.close()
            target.replace(brief)
        finally:
            target.unlink(missing_ok=True)
    return brief


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Finish a saved Tita brief using a JSON evidence plan on stdin.")
    parser.add_argument("directory", type=Path, help="Directory containing the archived run")
    args = parser.parse_args()
    try:
        print(finish(args.directory, json.load(sys.stdin)))
    except (ValueError, OSError) as error:
        parser.exit(1, f"Tita: {error}\n")

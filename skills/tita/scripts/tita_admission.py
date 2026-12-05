"""Admit retrieved contributions once, before archiving or selecting quotations."""
import argparse
import re
import unicodedata
from collections import defaultdict, deque
from datetime import date

from lib import dates, entity_extract, schema
from tita_attribution import attribute
from tita_quotes import QUOTED, speaker_affiliation


# These adapters identify the public account by its unique handle. Other
# platforms may supply a non-unique display name and require a native ID.
HANDLE_PLATFORMS = {"x", "reddit", "github", "bluesky", "truthsocial", "stocktwits"}


def subject_account(value):
    platform, _, account = value.partition(":")
    platform = platform.casefold()
    if re.fullmatch(r"[a-z][a-z0-9_]*", platform) and re.fullmatch(r"id/[^\s]+", account):
        return platform, account
    if platform in HANDLE_PLATFORMS and re.fullmatch(r"@?[\w.-]+(?:@[\w.-]+)?", account):
        return platform, "@" + account.lstrip("@").casefold()
    raise argparse.ArgumentTypeError("expected a platform:handle or platform:id/native-id")


def _account_evidence(row, accounts):
    if row.contribution_type == "reported_quote":
        return False
    linked = False
    for platform, account in accounts:
        if row.platform != platform:
            continue
        if account.startswith("id/"):
            owns = account[3:] == row.metadata.get("author_id")
        else:
            owns = bool(row.author and row.author.lstrip("@").casefold() == account[1:])
            # A bare email domain or a longer handle is not a mention.
            linked |= bool(re.search(r"(?<![\w@])" + re.escape(account) + r"(?![\w@]|[.-]\w)",
                                     row.original_text.casefold()))
        if owns:
            row.metadata.update(subject_voice=True, subject_account=f"{platform}:{account}")
            return True
    return linked


def _context_refs(row, records, rejected):
    """Use native links, never a shared article URL or the search query."""
    if row.parent_id in records:
        yield row.parent_id
    elif row.parent_id not in rejected and row.contribution_type in {"reply", "comment", "transcript"}:
        thread = row.metadata.get("thread_id")
        if thread in records:
            yield thread
    quoted = row.metadata.get("quoted_id")
    if quoted in records:
        yield quoted


def _reachable(seeds, neighbors):
    found = set(seeds)
    queue = deque(found)
    while queue:
        for key in neighbors.get(queue.popleft(), ()):
            if key not in found:
                found.add(key)
                queue.append(key)
    return found


# The inherited identity matcher looks for whole words. Han and kana do
# not need whitespace between a proper name and the surrounding sentence.
_UNSPACED = re.compile(r"([\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U0002fa1f])")


def _search_text(value):
    return _UNSPACED.sub(r" \1 ", unicodedata.normalize("NFKC", value))


def _evidence(row):
    brand = row.metadata.get("brand") if row.contribution_type == "review" else None
    return schema.SourceItem(row.id, row.platform, _search_text(row.title or ""),
                             _search_text(row.original_text), "",
                             snippet=_search_text(brand) if isinstance(brand, str) else "")


def _grounded(subject, report, rows, children, anchors, person, accounts, include):
    plan = getattr(report, "query_plan", None)
    anchors = anchors or getattr(plan, "person_identity_anchors", ())
    person = person or getattr(plan, "person_run", False)
    anchors = [_search_text(anchor) for anchor in anchors]
    name = _search_text(subject)
    evidence = {key: _evidence(row) for key, row in rows.items()}
    mentions = {key for key, item in evidence.items()
                if entity_extract.matches_person_identity(item, [name])}
    if anchors or person:
        # An affiliation alone does not make criticism of an employer about its CEO.
        # It may distinguish the identity of a named person in the reply itself.
        anchors_in_text = (key for key, item in evidence.items()
                           if entity_extract.matches_person_identity(item, anchors, person_run=True))
        mentions &= _reachable(anchors_in_text, children)
    mentions.update(key for key, row in rows.items() if _account_evidence(row, accounts))
    mentions.update(include & rows.keys())
    grounded = _reachable(mentions, children)
    if person:
        _identify_subject_quotes(subject, rows, grounded, anchors)
    return grounded


def _normalized_identity(value):
    return " ".join(_search_text(value).casefold().split())


def _identify_subject_quotes(subject, rows, grounded, anchors):
    subject_name = _normalized_identity(subject)
    anchor_names = {_normalized_identity(anchor) for anchor in anchors}
    for key in grounded:
        row = rows[key]
        if (row.contribution_type != "reported_quote"
                or row.metadata.get("web_backend") != "tavily"
                or row.metadata.get("publication_verified_from") != "publisher_page"
                or _normalized_identity(row.author or "") != subject_name):
            continue
        parent = rows.get(row.parent_id)
        # Only the publisher's introduction for this quotation can establish
        # the identity of its named speaker.
        passage = parent.original_text if parent else ""
        matches = [quote for quote in QUOTED.finditer(passage) if row.original_text in quote.groups()]
        if (len(matches) == 1
                and (affiliation := speaker_affiliation(passage, matches[0], row.author))
                and _normalized_identity(affiliation) in anchor_names):
            row.metadata.update(subject_voice=True, subject_voice_evidence="publisher identification of the speaker's affiliation")
        else:
            row.metadata["subject_identity_unconfirmed"] = True


def admit(subject, report, records, gaps, *, anchors=(), person=False, accounts=(),
          include=frozenset(), exclude=frozenset()):
    start, end = date.fromisoformat(report.range_from), date.fromisoformat(report.range_to)
    rows, published_days = {}, {}
    for key, row in records.items():
        if key in exclude or row.contribution_type == "repost" or not row.original_text.strip():
            continue
        if row.contribution_type == "transcript" and not row.published_at:
            video = records.get(row.parent_id)
            if (video and video.contribution_type == "caption" and row.platform == video.platform
                    and row.metadata.get("thread_id") == video.id and video.published_at):
                row.published_at = video.published_at
                row.metadata["date_basis"] = "video_publication"
        published = dates.parse_date(row.published_at)
        day = published.date() if published else None
        if day is None or day <= end:
            rows[key] = row
            published_days[key] = day
    parents = {}
    children = defaultdict(list)
    for key, row in rows.items():
        parents[key] = list(_context_refs(row, rows, exclude))
        for parent in parents[key]:
            children[parent].append(key)

    grounded = _grounded(subject, report, rows, children, anchors, person, accounts, include)
    # Resolve repeats against all public provenance before filtering old reports.
    attribute(list(rows.values()), subject)
    current = set()
    for key in grounded:
        row = rows[key]
        day = published_days[key]
        if day is None:
            gaps.setdefault(row.platform, set()).add(
                "Some relevant records lacked a verifiable publication date.")
        elif start <= day and not row.metadata.get("quoted_year"):
            current.add(key)

    retained = _reachable(current, parents) & grounded
    # Keep the origin of a grounded assessment traceable even when the
    # assessment itself introduced the subject. The origin is context only.
    retained.update(key for key in grounded if rows[key].metadata.get("quoted_year")
                    and rows[key].parent_id in retained)
    provenance = {}
    for key, row in rows.items():
        links = [row.metadata.get("quoted_id"), row.metadata.get("quoted_origin_id")]
        if row.contribution_type == "reported_quote":
            links.append(row.parent_id)
        provenance[key] = [link for link in links if link in rows]
    retained = _reachable(retained, provenance)
    for key in retained:
        rows[key].metadata["window_role"] = "current" if key in current else "context"
    return [rows[key] for key in sorted(retained)]

"""Resolve who contributed each remark before writing the brief or archive."""
from collections import defaultdict
import re


def _role(record, subject, words, parent):
    if record.metadata.get("subject_voice"):
        return "subject", subject, "grounded subject account"
    if record.contribution_type == "reported_quote" and parent and record.author:
        name, company = re.escape(record.author), re.escape(subject)
        title = r"(?P<role>spokesperson|employee|customer)"
        # Scope the description to the speaker introduction for THIS quote.
        for match in _QUOTED.finditer(parent.original_text):
            if record.original_text not in match.groups():
                continue
            before = parent.original_text[:match.start()]
            suffix = parent.original_text[match.end():]
            label = rf"(?<![\w-]){company}(?:['’]s)?\s+{title}\s+{name}\b"
            evidence = (re.search(rf"{label}\s+{_VERB}\s*[:,]?\s*$", before, re.I)
                        or re.match(rf"^\s*[,—-]?\s*{_VERB}\s+{label}", suffix, re.I))
            if evidence:
                return evidence["role"].casefold(), subject, evidence[0].strip()
    if (record.contribution_type == "review" and record.metadata.get("verified_purchase") is True
            and (record.metadata.get("brand") or "").casefold() == subject.casefold()):
        return "customer", subject, "verified purchase of the named brand"
    # Require a first-person declaration at a sentence boundary. A mention of
    # another employer with the same first word does not establish affiliation.
    company = re.escape(subject)
    end = r"(?=$|[\n,.!?:;]|\s+(?:and|as|in the)\b)"
    patterns = (
        ("spokesperson", rf"(?:hablo en nombre de|falo em nome (?:de|da|do)|speaking on behalf of|on behalf of|as (?:an? |the )?(?:official )?spokesperson for) {company}{end}"),
        ("employee", rf"(?:(?:trabajo en|trabalho (?:na|no)|I work (?:at|for)) {company}|I(?: am|'m|’m) (?:an? |the ){company} employee){end}"),
        ("customer", rf"(?:I(?: am|'m|’m) (?:an? )?{company} customer|as an? {company} customer){end}"),
    )
    words = _QUOTED.sub(" ", words or "")
    for role, expression in patterns:
        match = re.search(rf"(?:^|(?<=[.!?])\s+)({expression})", words or "", re.IGNORECASE)
        if match:
            return role, subject, match[1]
    return "unknown", None, None


_ANONYMOUS = {"[deleted]", "[removed]", "unknown", "anonymous", "deleted user", "amazon customer"}


def _speaker(row):
    name = (row.author or "").strip()
    return name if name and name.casefold() not in _ANONYMOUS else None


def _speaker_keys(records):
    # Lanes sometimes expose a handle only. Resolve it against observed native
    # account IDs only when the mapping within this platform is unambiguous.
    aliases = defaultdict(set)
    for row in records:
        if (speaker := _speaker(row)) and (account := row.metadata.get("author_id")):
            aliases[row.platform, speaker.casefold().lstrip("@")].add(str(account))
    keys = {}
    for row in records:
        name = _speaker(row)
        label = name.casefold().lstrip("@") if name else None
        account = row.metadata.get("author_id")
        known = aliases.get((row.platform, label), set())
        if account or len(known) == 1:
            keys[row.id] = f"{row.platform}:id/{account or next(iter(known))}"
        elif label and not known:
            keys[row.id] = f"{row.platform}:name/{label}"
        else:
            keys[row.id] = None
    return keys


# Match quoted words before looking for a speaker. Straight and typographic
# quotes and Markdown quotations are common in native forum/social text.
_QUOTED = re.compile(r'“([^“”]+)”|"([^"\n]+)"|«([^«»]+)»|(?m:^>[ \t]?([^\n]+))')
_URL = re.compile(r'https?://\S+')
_VERB = r"(?:said|says|wrote|writes|dijo|disse|escribió)"


def _normalized(text):
    return " ".join(text.casefold().split())


def _assessment(text, speaker):
    """Return the author's contiguous words, excluding attribution and links."""
    # Keep the selection an exact substring for a later quote citation.
    words = max(_URL.split(text), key=len).strip(" \t\n—–-,:")
    name = re.escape((speaker or "").lstrip("@"))
    if name:
        if re.fullmatch(rf"@?{name}", words, re.I):
            return None
        words = re.sub(rf"(?i)(?:^|\s)@?{name}\s+{_VERB}\s*[:,]?$", "", words).strip()
        words = re.sub(rf"(?i)^(?:{_VERB}\s+@?{name}|@?{name}\s+{_VERB})\b[,.:\s]*", "", words).strip()
    return words if words and words in text and re.search(r"\w", words) else None


def _quote_parts(row, by_id, word_index):
    """Return quoted target and independent wording; a target may be missing."""
    ref = row.metadata.get("quoted_id") or row.metadata.get("reposted_id")
    text = row.original_text
    if row.contribution_type == "repost":
        return ref, "repetition", None
    target = by_id.get(ref)
    if ref and target and target.original_text and target.original_text in text:
        before, _, after = text.partition(target.original_text)
        # Quote delimiters belong to the embedded statement, not the poster.
        pieces = (before.rstrip('“"«'), after.lstrip('”"»'))
        words = max((_assessment(s, _speaker(target)) or "" for s in pieces), key=len)
        return ref, "assessment" if words else "repetition", words or None
    parts, refs, end = [], [], 0
    for match in _QUOTED.finditer(text):
        quote = next(group for group in match.groups() if group is not None)
        candidates = word_index.get(_normalized(quote), ())
        if not candidates and not ref:
            # A standalone quotation still belongs to an unidentified speaker.
            # Quotation marks around a product name inside a sentence do not.
            if _assessment(text[:match.start()] + text[match.end():], None):
                continue
        candidate = target or (candidates[0] if candidates else None)
        speaker = _speaker(candidate) if candidate else None
        if not target and any((_speaker(r) or "").casefold() != (speaker or "").casefold() for r in candidates):
            candidate, speaker = None, None
        parts.append(_assessment(text[end:match.start()], speaker))
        end = match.end()
        refs.append(ref or (candidate.id if candidate else None))
    if refs:
        parts.append(_assessment(text[end:], speaker))
        words = max(filter(None, parts), key=len, default=None)
        return refs[0] if len(set(refs)) == 1 else None, "assessment" if words else "repetition", words
    if ref:
        words = _assessment(text, None)
        return ref, "assessment" if words else "repetition", words
    return None, "original", text


def attribute(records, subject):
    keys = _speaker_keys(records)
    by_id = {row.id: row for row in records}
    word_index = defaultdict(list)
    reported = {}
    for row in sorted(records, key=lambda r: (r.published_at or "~", r.partial, r.id)):
        if row.contribution_type == "reported_quote" and _speaker(row):
            # A reprint can have a new URL, publication date and byline.
            reported.setdefault((row.author.casefold(), _normalized(row.original_text)), row.id)
            keys[row.id] = f"reported:name/{row.author.casefold()}"
        if row.original_text and not (row.metadata.get("context_only") or row.metadata.get("is_bot")):
            word_index[_normalized(row.original_text)].append(row)
    # A report can explicitly link to the original post. Require the direct
    # permalink, named speaker and wording before carrying an affiliation across
    # platforms. A similar account name by itself is insufficient.
    for row in records:
        if row.contribution_type != "reported_quote" or not _speaker(row):
            continue
        label, wording = row.author.casefold(), _normalized(row.original_text)
        parent = by_id.get(row.parent_id)
        if not parent:
            continue
        links = {link.rstrip(".,;)") for link in _URL.findall(parent.original_text)}
        matches = [item.id for item in word_index[wording] if item.contribution_type not in
                   {"report", "report_excerpt", "reported_quote", "quote_post", "repost"}
                   and item.source_link_kind == "direct" and item.source_url in links
                   and (_speaker(item) or "").casefold() == label]
        if len(matches) == 1:
            reported[label, wording] = matches[0]

    repeats = {}
    for row in records:
        if row.contribution_type == "reported_quote" and _speaker(row):
            first = reported[row.author.casefold(), _normalized(row.original_text)]
            if first == row.id:
                ref, relation, words = None, "reported", row.original_text
            else:
                ref, relation, words = first, "repetition", None
        else:
            ref, relation, words = _quote_parts(row, by_id, word_index)
        if row.metadata.get("context_only") or row.metadata.get("is_bot"):
            relation, words = "context", None
        if ref:
            row.metadata["quoted_origin_id"] = ref
        if relation == "repetition":
            repeats[row.id] = ref
        role, affiliation, evidence = _role(row, subject, words, by_id.get(row.parent_id))
        if role == "spokesperson":
            row.metadata["subject_voice"] = True
        row.metadata["attribution"] = {
            "speaker": _speaker(row), "speaker_key": keys[row.id], "role": role,
            "affiliation": affiliation, "role_evidence": evidence,
            "origin_id": row.id, "relationship": relation, "words": words,
        }
    # The source introducing a quote may establish the original speaker's
    # affiliation. Keep its archive reference so the classification is auditable.
    for row_id, target in repeats.items():
        row = by_id[row_id]
        if row.contribution_type == "reported_quote" and target in by_id:
            source = row.metadata["attribution"]
            original = by_id[target].metadata["attribution"]
            if source["role"] != "unknown" and original["role"] == "unknown":
                original.update(role=source["role"], affiliation=source["affiliation"],
                                role_evidence=source["role_evidence"], role_source_id=row_id)
                if source["role"] == "spokesperson":
                    by_id[target].metadata["subject_voice"] = True
    # Follow chains after every row has been annotated. Captures may arrive
    # before their quoted post or point into an incomplete/cyclic thread.
    for row_id, target in repeats.items():
        seen = {row_id}
        while target in repeats and target not in seen:
            seen.add(target)
            target = repeats[target]
        target = target if target not in seen else None
        origin = by_id[target].metadata["attribution"] if target in by_id else {}
        by_id[row_id].metadata["attribution"].update(
            origin_id=target, speaker=origin.get("speaker"), speaker_key=origin.get("speaker_key"),
            role=origin.get("role", "unknown"), affiliation=origin.get("affiliation"),
            role_evidence=origin.get("role_evidence"))

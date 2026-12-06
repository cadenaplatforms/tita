"""Adjacent public attributions shared by social and reporting sources."""
import re

# Recognize an explicit, adjacent named-speaker attribution only. Keep every
# other quotation in the original report with its byline, without guessing.
QUOTED = re.compile(r'“([^“”]+)”|"([^"\n]+)"|«([^«»]+)»')
_WORD = r"[A-ZÀ-ÖØ-Þ][^\W\d_]*(?:[-’'][^\W\d_]+)*"
_NAME = rf"(?P<name>{_WORD}(?:[ \t]+{_WORD}){{0,3}})"
REPORTING_VERB = r"(?:said|wrote|says|writes|told us|dijo|afirmó|escribió|disse|afirmou)"
_ROLE = r"(?i:customer|employee|spokesperson|representative|reporter|journalist)"
# A title belongs to the introduction when a name follows it. Preserve role
# words appearing as surnames ("Jo Customer") and similarly spelled names.
_DESCRIPTION = rf"(?:(?:{_WORD}(?:['’]s)?[ \t]+){{0,4}}{_ROLE}[ \t]+)?"
_BEFORE = re.compile(rf"(?<![\w’'-]){_DESCRIPTION}{_NAME}\s+{REPORTING_VERB}\s*[:,]?\s*$")
_AFTER = re.compile(
    rf"^\s*[,—-]?\s*(?:{REPORTING_VERB}\s+{_DESCRIPTION}{_NAME}(?=\s*[,.;:!?—)]|$)"
    rf"|{_DESCRIPTION}(?P<after>{_WORD}(?:[ \t]+{_WORD}){{0,3}})\s+{REPORTING_VERB}\b)"
)

_UNNAMED = re.compile(rf"\b(?:(?:an?|the|one) (?:{_ROLE}|source|reader)|he|she|they)\s+{REPORTING_VERB}\s*[:,]?\s*$", re.I)
_YEAR = re.compile(r"\b(?:in|en|em)\s+((?:19|20)\d{2})\s*,?\s*$", re.I)


def introduction(text, quote):
    """Return (named speaker, start, end) for an explicitly introduced quotation."""
    before = _BEFORE.search(text[:quote.start()])
    after = None if before else _AFTER.match(text[quote.end():])
    if not (before or after):
        unnamed = _UNNAMED.search(text[:quote.start()])
        return (None, unnamed.start(), quote.end()) if unnamed else None
    if before:
        speaker = before["name"]
        start, end = before.start(), quote.end()
    else:
        speaker = after["name"] or after["after"]
        start, end = quote.start(), quote.end() + after.end()
    if speaker.casefold() in {"i", "he", "she", "they", "we", "it", "él", "ella"}:
        speaker = None
    return speaker, start, end


def speaker_affiliation(text, quote, speaker):
    """Return the affiliation explicitly attached to this named quote speaker."""
    intro = introduction(text, quote)
    if not intro or intro[0] != speaker:
        return None
    adjacent = text[intro[1]:quote.start()] or text[quote.end():intro[2]]
    label = re.fullmatch(
        rf"(?:{REPORTING_VERB}\s+)?(?P<affiliation>.+?)(?:['’]s)?[ \t]+"
        rf"(?P<role>{_ROLE})[ \t]+{re.escape(speaker)}"
        rf"(?:\s+{REPORTING_VERB})?\s*[:,]?\s*",
        adjacent.lstrip(" \t\n,—-"),
    )
    if label and label["role"].casefold() != "customer":
        return label["affiliation"]
    return None


def date_evidence(text, quote):
    """A year attached to this introduction timestamps the remark only to that year."""
    intro = introduction(text, quote)
    if not intro:
        return {}
    dated = _YEAR.search(text[:intro[1]])
    return {"quoted_year": int(dated[1]), "quote_date_evidence": dated[0].strip()} if dated else {}


def named_quotes(text):
    for quote in QUOTED.finditer(text):
        intro = introduction(text, quote)
        if intro and intro[0]:
            yield quote, intro[0]


def report_assessment(text, introductions):
    """Find a signed sentence outside the quoted speakers and their introductions."""
    parts = []
    end = 0
    for intro in introductions:
        if not intro:
            return None
        before = text[end:intro[1]]
        # A lead-in such as "On Acme's service," is part of the introduction.
        sentence = re.search(r"(?s)^.*[.!?](?=\s|$)", before)
        if sentence:
            parts.append(sentence[0])
        end = intro[2]
    parts.append(text[end:])
    candidates = (part.strip().lstrip(".,:;—- ").strip() for part in parts)
    return max((part for part in candidates if len(part.split()) > 1 and not re.search(r"https?://", part)),
               default=None, key=len)

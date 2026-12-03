"""Tita's public archive record and cross-run identity contract."""
from dataclasses import dataclass, field, replace
import hashlib
import json


def stable_id(platform, contribution_type, native_id, *, url=None, author=None,
              published_at=None, text=None, parent_id=None):
    """Prefer platform identity. For anonymous fragments use the available provenance."""
    if native_id:
        return f"{platform}:{native_id}"
    evidence = [contribution_type, url, parent_id, author, published_at, text]
    digest = hashlib.sha256(json.dumps(evidence, ensure_ascii=False).encode()).hexdigest()
    return f"{platform}:sha256-{digest}"


@dataclass
class Contribution:
    id: str
    platform: str
    contribution_type: str
    original_text: str
    native_id: str | None = None
    author: str | None = None
    published_at: str | None = None
    source_url: str | None = None
    source_link_kind: str | None = None
    parent_id: str | None = None
    title: str | None = None
    partial: bool = False
    score: int | float | None = None
    metadata: dict = field(default_factory=dict)


def merge_observations(left: Contribution, right: Contribution) -> Contribution:
    """Combine two source observations of the same native contribution."""
    def wording_quality(record):
        # Native reference types distinguish an author's own words from a
        # quoted original or a silent repost rendered as plain text elsewhere.
        reference = record.contribution_type in {"repost", "quote_post"}
        return reference, not record.partial, len(record.original_text), record.original_text

    primary, other = sorted((left, right), key=wording_quality, reverse=True)
    link = primary
    if not link.source_url or (other.source_url and other.source_link_kind == "direct"
                               and link.source_link_kind != "direct"):
        link = other
    return replace(
        primary,
        author=primary.author or other.author,
        published_at=primary.published_at or other.published_at,
        parent_id=primary.parent_id or other.parent_id,
        title=primary.title or other.title,
        native_id=primary.native_id or other.native_id,
        source_url=link.source_url,
        source_link_kind=link.source_link_kind,
        score=primary.score if primary.score is not None else other.score,
        metadata={**other.metadata, **primary.metadata},
    )

"""Tita's public archive record and cross-run identity contract."""
from dataclasses import dataclass, field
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

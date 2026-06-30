"""Duplicate prevention: per-topic index of already-processed sources.

The pipeline records every (topic, url) it finishes successfully here. Before a
new job runs, it checks this index: a hit (without #force) means "we already made
a Notion page for this" — reply with the previous link, touch nothing. This keeps
the NotebookLM RAG corpus clean and avoids duplicate Notion pages.

Two layers, mirroring the topic-db cache:
* on disk under ``.state/processed/<topic>.json`` (gitignored runtime state);
* matched on a NORMALIZED url so the same source written two slightly different
  ways (youtu.be vs watch?v=, utm_* params, trailing slash) counts as one.

``base_dir=None`` keeps the index purely in memory (used by offline tests so they
never touch real .state).
"""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .config import STATE_DIR

log = logging.getLogger("agentnotes.dedup")

PROCESSED_DIR = STATE_DIR / "processed"

# Query params that never change which resource a URL points at — drop them so a
# shared/tracked copy of a link dedups against the clean one.
_TRACKING_EXACT = {
    "fbclid", "gclid", "gclsrc", "dclid", "si", "igshid",
    "mc_cid", "mc_eid", "ref", "ref_src", "spm", "feature",
}


def _is_tracking(key: str) -> bool:
    k = key.lower()
    return k.startswith("utm_") or k in _TRACKING_EXACT


def normalize_url(raw: str) -> str:
    """Canonicalize a URL into a stable dedup key.

    - scheme coerced to https, host lowercased, leading ``www.`` / ``m.`` dropped;
    - YouTube ``youtu.be/ID`` and ``youtube.com/watch?v=ID`` collapse to one key;
    - tracking params removed, remaining params sorted, fragment dropped, trailing
      slash trimmed.
    This is an identity key only (never fetched), so coercing the scheme is safe.
    """
    parts = urlsplit((raw or "").strip())
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host == "m.youtube.com":
        host = "youtube.com"
    path = parts.path
    query = [(k, v) for k, v in parse_qsl(parts.query) if not _is_tracking(k)]

    vid = None
    if host == "youtu.be":
        vid = path.lstrip("/").split("/")[0]
    elif host == "youtube.com" and path == "/watch":
        vid = dict(query).get("v")
    if vid:
        host, path, query = "youtube.com", "/watch", [("v", vid)]

    path = path.rstrip("/")
    query.sort()
    return urlunsplit(("https", host, path, urlencode(query), ""))


def file_digest(path: str) -> str:
    """Content hash of a local file — the dedup key for uploaded sources (PDF/DOCX/...).

    Keyed on bytes, not filename, so the same paper re-sent under a different name still
    dedups.
    """
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


@dataclass
class ProcessedIndex:
    base_dir: Path | None = PROCESSED_DIR  # None == in-memory only (tests)
    _cache: dict = field(default_factory=dict)  # topic -> {norm_url: {...}}

    @classmethod
    def load(cls, base_dir: Path | None = PROCESSED_DIR) -> ProcessedIndex:
        return cls(base_dir=base_dir)

    def _path(self, topic: str) -> Path:
        return self.base_dir / f"{topic}.json"

    def _topic_map(self, topic: str) -> dict:
        if topic in self._cache:
            return self._cache[topic]
        data: dict = {}
        if self.base_dir is not None and self._path(topic).exists():
            try:
                data = json.loads(self._path(topic).read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as e:
                log.warning("could not read processed index %s: %s", self._path(topic), e)
        self._cache[topic] = data
        return data

    def _lookup(self, topic: str, key: str) -> dict | None:
        return self._topic_map(topic).get(key)

    # ---- explicit-key access (caller computed the key; used by the source layer) ----
    def lookup_key(self, topic: str, key: str) -> dict | None:
        return self._lookup(topic, key)

    def record_key(self, topic: str, key: str, notion_url: str, ref: str) -> None:
        self._record(topic, key, notion_url, ref)

    def _record(self, topic: str, key: str, notion_url: str, ref: str) -> None:
        m = self._topic_map(topic)
        m[key] = {
            "notion_url": notion_url,
            "ref": ref,  # original url / filename, for human-readable inspection
            "ts": datetime.now(UTC).astimezone().isoformat(timespec="seconds"),
        }
        if self.base_dir is None:
            return
        try:
            self.base_dir.mkdir(parents=True, exist_ok=True)
            self._path(topic).write_text(
                json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as e:
            log.warning("could not persist processed index for %s: %s", topic, e)

    # ---- URL sources (keyed on the normalized URL) ----
    def lookup(self, topic: str, url: str) -> dict | None:
        """Return the stored record for an already-processed (topic, url), or None."""
        return self._lookup(topic, normalize_url(url))

    def record(self, topic: str, url: str, notion_url: str) -> None:
        """Mark (topic, url) done. Called only after a job fully succeeds."""
        self._record(topic, normalize_url(url), notion_url, url)

    # ---- File sources (keyed on the file's content hash) ----
    def lookup_file(self, topic: str, file_path: str) -> dict | None:
        """Return the stored record for an already-processed (topic, file), or None."""
        return self._lookup(topic, file_digest(file_path))

    def record_file(self, topic: str, file_path: str, notion_url: str) -> None:
        """Mark (topic, file-content) done. Called only after a job fully succeeds."""
        self._record(topic, file_digest(file_path), notion_url, Path(file_path).name)

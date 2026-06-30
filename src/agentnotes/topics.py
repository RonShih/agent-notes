"""Topic registry: routes each job to a NotebookLM notebook + a Notion database.

Two layers, deliberately split so the committed definitions never churn with the
per-deployment cache:

* ``topics.json`` (committed)  — definitions: aliases + notebook name + Notion DB
  title for each topic. Editing this is the ONLY manual step to add a topic.
* ``.state/topic_dbs.json`` (gitignored) — cache of ``topic -> notion_db_id``,
  filled in the first time a topic's Notion DB is auto-created so we never build a
  duplicate DB on later jobs.

A topic is chosen by an inline ``#tag`` in the incoming message; the tag is matched
against the topic key and its aliases after normalization (lowercase, spaces /
hyphens / underscores stripped), so ``#ai-agent`` / ``#aiagent`` / ``#ai`` all
resolve. Unknown / missing / conflicting tags are rejected upstream (fail-closed),
which keeps the RAG corpora clean — a typo can't silently spawn a junk notebook.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from .config import ROOT, STATE_DIR

log = logging.getLogger("agentnotes.topics")

TOPICS_FILE = ROOT / "topics.json"
TOPIC_DB_CACHE = STATE_DIR / "topic_dbs.json"

_NORM_RE = re.compile(r"[\s_\-]+")
# Inline topic tags: "#ai", "#ai-agent", "#博士". Stop at whitespace or another '#'.
_TAG_RE = re.compile(r"#([^\s#]+)")


def normalize(s: str) -> str:
    return _NORM_RE.sub("", (s or "").strip().lower())


def extract_tags(text: str) -> list[str]:
    """Return the raw tag tokens (without '#') found in a message, in order."""
    return _TAG_RE.findall(text or "")


@dataclass
class TopicRegistry:
    defs: dict  # topic_key -> {"aliases": [...], "notebook": str, "notion_db_title": str}
    cache: dict  # topic_key -> notion_db_id
    cache_path: Path | None = None  # None == in-memory only (tests)
    _alias_index: dict = field(default_factory=dict)  # normalized alias/key -> topic_key

    def __post_init__(self) -> None:
        index: dict[str, str] = {}
        for key, spec in self.defs.items():
            for token in [key, *(spec.get("aliases") or [])]:
                norm = normalize(token)
                if norm:
                    index[norm] = key
        self._alias_index = index

    @classmethod
    def load(cls, *, defs_path: Path = TOPICS_FILE, cache_path: Path = TOPIC_DB_CACHE
             ) -> TopicRegistry:
        defs = json.loads(defs_path.read_text(encoding="utf-8"))
        cache: dict = {}
        if cache_path.exists():
            try:
                cache = json.loads(cache_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as e:
                log.warning("could not read topic db cache %s: %s", cache_path, e)
        return cls(defs=defs, cache=cache, cache_path=cache_path)

    # ---- resolution ----
    def resolve(self, tag: str) -> str | None:
        """Resolve one tag (alias or key) to a canonical topic key, or None."""
        return self._alias_index.get(normalize(tag))

    def resolve_message(self, text: str) -> tuple[str | None, str | None]:
        """Resolve the topic from a message's inline tags.

        Returns ``(topic, error)``: exactly one of the two is set. ``error`` is a
        short reason ("missing" / "ambiguous") so the caller can pick the reply.
        """
        topics = {t for t in (self.resolve(tag) for tag in extract_tags(text)) if t}
        if len(topics) == 1:
            return next(iter(topics)), None
        if not topics:
            return None, "missing"
        return None, "ambiguous"

    # ---- per-topic accessors ----
    def notebook(self, topic: str) -> str:
        return self.defs[topic]["notebook"]

    def notion_db_title(self, topic: str) -> str:
        return self.defs[topic]["notion_db_title"]

    def notion_db_id(self, topic: str) -> str:
        return (self.cache.get(topic) or "").strip()

    def set_notion_db_id(self, topic: str, db_id: str) -> None:
        """Cache a newly-created DB id so future jobs reuse it (no duplicate DBs)."""
        db_id = (db_id or "").strip()
        if not db_id or self.cache.get(topic) == db_id:
            return
        self.cache[topic] = db_id
        if self.cache_path is None:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(
                json.dumps(self.cache, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as e:
            log.warning("could not persist topic db cache: %s", e)

    # ---- user-facing help ----
    def menu_text(self) -> str:
        """A short '請標一個 topic' menu listing each topic's primary tag."""
        lines = [f"- #{key}（{self.notion_db_title(key)}）" for key in self.defs]
        return (
            "請在訊息裡用 #標籤 指定要放哪個 topic，例如 `#ai 你的連結`。\n"
            "目前可用的 topic：\n" + "\n".join(lines)
        )

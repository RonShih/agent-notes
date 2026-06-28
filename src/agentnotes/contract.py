"""Default-FAIL evidence contract (from cwc-long-running-agents).

Every job starts with every gate marked ``{"passes": false}``. A gate flips to
true ONLY after an evaluator has actually read the produced artifact. The bot
never reports success unless ``all_pass()`` is true. This is the structural
guard against silent failure.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

# The two gates of the pipeline, in order.
GATES = ("notebooklm_report", "notion_page")


@dataclass
class Contract:
    path: Path
    state: dict = field(default_factory=dict)

    @classmethod
    def create(cls, job_dir: Path) -> "Contract":
        """Create a fresh Default-FAIL contract for a job."""
        job_dir.mkdir(parents=True, exist_ok=True)
        state = {g: {"passes": False, "evidence": None, "note": None} for g in GATES}
        c = cls(path=job_dir / "contract.json", state=state)
        c._save()
        return c

    @classmethod
    def load(cls, job_dir: Path) -> "Contract":
        path = job_dir / "contract.json"
        return cls(path=path, state=json.loads(path.read_text(encoding="utf-8")))

    def _save(self) -> None:
        self.path.write_text(
            json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def pass_gate(self, gate: str, evidence: str, note: str | None = None) -> None:
        """Flip a gate to passing. ``evidence`` must describe what was actually read."""
        if gate not in self.state:
            raise KeyError(f"unknown gate: {gate}")
        if not evidence:
            raise ValueError("cannot pass a gate without evidence")
        self.state[gate] = {"passes": True, "evidence": evidence, "note": note}
        self._save()

    def fail_gate(self, gate: str, note: str) -> None:
        """Record a failure reason; keeps passes=false."""
        if gate not in self.state:
            raise KeyError(f"unknown gate: {gate}")
        self.state[gate] = {"passes": False, "evidence": None, "note": note}
        self._save()

    def passed(self, gate: str) -> bool:
        return bool(self.state.get(gate, {}).get("passes"))

    def all_pass(self) -> bool:
        return all(self.passed(g) for g in GATES)

    def first_failure_note(self) -> str | None:
        for g in GATES:
            if not self.passed(g):
                return self.state.get(g, {}).get("note") or f"{g} 未通過"
        return None

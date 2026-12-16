"""Persisted JSON state for resumable git-evolve operations."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .git import EvolveError, GitRepo
from .graph import BranchUpdate, Step

STATE_VERSION = 1
STATE_FILENAME = "evolve-state.json"


@dataclass
class EvolveState:
    """Serializable state of an in-progress evolve operation."""

    source: str
    destination: str
    destination_branch: str | None
    original_head: str
    original_branch: str | None
    steps: list[Step]
    current_index: int
    old_to_new: dict[str, str]
    branch_updates: list[BranchUpdate]
    collapsed: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": STATE_VERSION,
            "source": self.source,
            "destination": self.destination,
            "destination_branch": self.destination_branch,
            "original_head": self.original_head,
            "original_branch": self.original_branch,
            "steps": [{"commit": s.commit, "parent": s.parent} for s in self.steps],
            "current_index": self.current_index,
            "old_to_new": dict(self.old_to_new),
            "collapsed": list(self.collapsed),
            "branch_updates": [
                {"refname": b.refname, "old_commit": b.old_commit}
                for b in self.branch_updates
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EvolveState:
        version = data.get("version")
        if version != STATE_VERSION:
            raise EvolveError(
                f"Unsupported evolve state version: {version!r} (expected {STATE_VERSION})"
            )
        return cls(
            source=data["source"],
            destination=data["destination"],
            destination_branch=data.get("destination_branch"),
            original_head=data["original_head"],
            original_branch=data.get("original_branch"),
            steps=[Step(commit=s["commit"], parent=s["parent"]) for s in data["steps"]],
            current_index=int(data["current_index"]),
            old_to_new=dict(data["old_to_new"]),
            collapsed=list(data.get("collapsed", [])),
            branch_updates=[
                BranchUpdate(refname=b["refname"], old_commit=b["old_commit"])
                for b in data["branch_updates"]
            ],
        )


def state_path(repo: GitRepo) -> Path:
    return repo.git_dir() / STATE_FILENAME


def state_exists(repo: GitRepo) -> bool:
    return state_path(repo).exists()


def save_state(repo: GitRepo, state: EvolveState) -> Path:
    path = state_path(repo)
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(state.to_dict(), indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, path)
    return path


def load_state(repo: GitRepo) -> EvolveState:
    path = state_path(repo)
    if not path.exists():
        raise EvolveError("No evolve operation in progress.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvolveError(f"Failed to read evolve state at {path}: {exc}") from exc
    return EvolveState.from_dict(data)


def clear_state(repo: GitRepo) -> None:
    path = state_path(repo)
    if path.exists():
        path.unlink()

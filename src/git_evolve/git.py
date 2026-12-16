"""Subprocess wrappers around Git commands and repository inspection helpers."""

from __future__ import annotations

import os
import subprocess
from collections import defaultdict
from pathlib import Path


class EvolveError(Exception):
    """User-facing error raised when git-evolve cannot proceed."""


class GitCommandError(EvolveError):
    """Raised when an underlying git command fails unexpectedly."""

    def __init__(
        self,
        args: list[str],
        returncode: int,
        stdout: str,
        stderr: str,
    ) -> None:
        self.args_list = args
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        detail = stderr.strip() or stdout.strip() or f"exit code {returncode}"
        super().__init__(f"git {' '.join(args)} failed: {detail}")


class GitRepo:
    """Thin wrapper around a Git working tree."""

    def __init__(self, cwd: Path | str | None = None) -> None:
        self.cwd: Path | None = Path(cwd) if cwd is not None else None

    def run(
        self,
        args: list[str],
        *,
        check: bool = True,
        input_text: str | None = None,
        env_extra: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.setdefault("GIT_TERMINAL_PROMPT", "0")
        if env_extra:
            env.update(env_extra)

        proc = subprocess.run(
            ["git", *args],
            cwd=str(self.cwd) if self.cwd is not None else None,
            input=input_text,
            text=True,
            capture_output=True,
            env=env,
        )
        if check and proc.returncode != 0:
            raise GitCommandError(args, proc.returncode, proc.stdout, proc.stderr)
        return proc

    def git_dir(self) -> Path:
        proc = self.run(["rev-parse", "--git-dir"])
        raw = Path(proc.stdout.strip())
        if raw.is_absolute():
            return raw.resolve()
        base = self.cwd if self.cwd is not None else Path.cwd()
        return (base / raw).resolve()

    def top_level(self) -> Path:
        proc = self.run(["rev-parse", "--show-toplevel"])
        return Path(proc.stdout.strip()).resolve()

    def rev_parse_commit(self, rev: str) -> str:
        proc = self.run(["rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"], check=False)
        if proc.returncode != 0:
            raise EvolveError(f"Invalid commit reference: {rev!r}")
        return proc.stdout.strip()

    def current_branch(self) -> str | None:
        proc = self.run(["symbolic-ref", "--quiet", "--short", "HEAD"], check=False)
        if proc.returncode != 0:
            return None
        return proc.stdout.strip() or None

    def local_branch_exists(self, branch_name: str) -> bool:
        proc = self.run(
            ["show-ref", "--verify", "--quiet", f"refs/heads/{branch_name}"],
            check=False,
        )
        return proc.returncode == 0

    def is_clean(self) -> bool:
        """Return True if there are no unstaged or staged changes to tracked files."""
        worktree_clean = self.run(["diff", "--quiet"], check=False).returncode == 0
        index_clean = self.run(["diff", "--cached", "--quiet"], check=False).returncode == 0
        return worktree_clean and index_clean

    def active_git_operation(self) -> str | None:
        gdir = self.git_dir()
        markers = [
            ("rebase-merge", "rebase"),
            ("rebase-apply", "rebase/am"),
            ("MERGE_HEAD", "merge"),
            ("CHERRY_PICK_HEAD", "cherry-pick"),
            ("REVERT_HEAD", "revert"),
            ("BISECT_LOG", "bisect"),
        ]
        for filename, label in markers:
            if (gdir / filename).exists():
                return label
        return None

    def list_local_branches(self) -> dict[str, list[str]]:
        """Map commit SHA -> sorted list of local branch refnames (refs/heads/*)."""
        proc = self.run(
            ["for-each-ref", "--format=%(objectname) %(refname)", "refs/heads/"]
        )
        mapping: dict[str, list[str]] = defaultdict(list)
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            sha, refname = line.split(" ", 1)
            mapping[sha].append(refname)
        return {sha: sorted(refs) for sha, refs in mapping.items()}

    def rev_list_parents(self, exclude_rev: str) -> list[tuple[str, list[str]]]:
        """Return (commit, parents) for commits reachable from local branches excluding exclude_rev."""
        proc = self.run(["rev-list", "--parents", "--branches", f"^{exclude_rev}"])
        results: list[tuple[str, list[str]]] = []
        for line in proc.stdout.splitlines():
            parts = line.strip().split()
            if not parts:
                continue
            results.append((parts[0], parts[1:]))
        return results

    def rev_list_ancestors(self, tip: str, stop_at: str) -> set[str]:
        """Return commits reachable from tip that are not reachable from stop_at."""
        proc = self.run(["rev-list", tip, f"^{stop_at}"])
        return {line.strip() for line in proc.stdout.splitlines() if line.strip()}

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        proc = self.run(["merge-base", "--is-ancestor", ancestor, descendant], check=False)
        return proc.returncode == 0

    def commit_subject(self, sha: str) -> str:
        proc = self.run(["show", "-s", "--format=%s", sha])
        return proc.stdout.strip()

    def commit_subjects(self, shas: list[str]) -> dict[str, str]:
        if not shas:
            return {}
        unique = list(dict.fromkeys(shas))
        proc = self.run(
            ["log", "--no-walk", "--stdin", "--format=%H%x00%s"],
            input_text="\n".join(unique) + "\n",
        )
        subjects: dict[str, str] = {}
        for line in proc.stdout.splitlines():
            if "\x00" in line:
                sha, subject = line.split("\x00", 1)
                subjects[sha] = subject
        return subjects

    def worktree_checked_out_branches(self) -> dict[str, Path]:
        """Return {refname: worktree_path} for branches checked out in OTHER worktrees."""
        current_top = self.top_level()
        proc = self.run(["worktree", "list", "--porcelain"])
        other_branches: dict[str, Path] = {}

        wt_path: Path | None = None
        branch_ref: str | None = None

        def flush() -> None:
            if wt_path is not None and branch_ref is not None:
                if wt_path != current_top:
                    other_branches[branch_ref] = wt_path

        for raw_line in proc.stdout.splitlines():
            line = raw_line.strip()
            if not line:
                flush()
                wt_path = None
                branch_ref = None
            elif line.startswith("worktree "):
                wt_path = Path(line[len("worktree ") :]).resolve()
            elif line.startswith("branch "):
                branch_ref = line[len("branch ") :]

        flush()
        return other_branches

    def checkout_detach(self, rev: str) -> None:
        self.run(["checkout", "--quiet", "--detach", rev])

    def checkout_branch(self, branch: str) -> None:
        self.run(["checkout", "--quiet", branch])

    def cherry_pick(self, commit: str) -> subprocess.CompletedProcess[str]:
        return self.run(["cherry-pick", commit], check=False)

    def cherry_pick_abort(self) -> None:
        self.run(["cherry-pick", "--abort"])

    def cherry_pick_continue(self) -> subprocess.CompletedProcess[str]:
        return self.run(
            ["-c", "core.editor=true", "cherry-pick", "--continue"],
            check=False,
        )

    def cherry_pick_head_exists(self) -> bool:
        return (self.git_dir() / "CHERRY_PICK_HEAD").exists()

    def unmerged_files(self) -> list[str]:
        proc = self.run(["diff", "--name-only", "--diff-filter=U"])
        return [line.strip() for line in proc.stdout.splitlines() if line.strip()]

    def has_staged_changes(self) -> bool:
        return self.run(["diff", "--cached", "--quiet"], check=False).returncode != 0

    def update_refs_atomic(self, updates: list[tuple[str, str, str]]) -> None:
        """Atomically update refs via `git update-ref --stdin` with old_sha checks."""
        if not updates:
            return
        lines = ["start"]
        for refname, new_sha, old_sha in updates:
            lines.append(f"update {refname} {new_sha} {old_sha}")
        lines.append("commit")
        self.run(["update-ref", "--stdin"], input_text="\n".join(lines) + "\n")

"""Descendant commit graph construction, loop exclusion, and DFS planning."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from .git import EvolveError, GitRepo


@dataclass(frozen=True)
class Step:
    """A single cherry-pick step from old commit onto its mapped parent."""

    commit: str
    parent: str


@dataclass(frozen=True)
class BranchUpdate:
    """A local branch ref scheduled to move once replay finishes."""

    refname: str
    old_commit: str

    @property
    def short_name(self) -> str:
        prefix = "refs/heads/"
        return self.refname[len(prefix) :] if self.refname.startswith(prefix) else self.refname


@dataclass(frozen=True)
class EvolvePlan:
    """Complete pre-computed execution plan for an evolve operation."""

    source: str
    destination: str
    destination_branch: str | None
    steps: list[Step]
    branch_updates: list[BranchUpdate]
    children_map: dict[str, list[str]]
    commit_to_branches: dict[str, list[str]]


def build_plan(
    repo: GitRepo,
    source_sha: str,
    dest_sha: str,
    dest_branch: str | None,
) -> EvolvePlan:
    """Discover local-branch descendants of source_sha and build a DFS replay plan.

    Excludes destination and its ancestors to prevent infinite loops or rebasing
    commits already on destination. Aborts if any merge commit is found in the
    target descendant subgraph.
    """
    commit_to_branches = repo.list_local_branches()

    if source_sha == dest_sha:
        return EvolvePlan(
            source=source_sha,
            destination=dest_sha,
            destination_branch=dest_branch,
            steps=[],
            branch_updates=[],
            children_map={},
            commit_to_branches=commit_to_branches,
        )

    rev_list = repo.rev_list_parents(source_sha)
    parents_map: dict[str, list[str]] = {}
    children_all: dict[str, list[str]] = defaultdict(list)

    for commit, parents in rev_list:
        parents_map[commit] = parents
        for parent in parents:
            children_all[parent].append(commit)

    # Sort children deterministically so traversal and tests are reproducible.
    for parent in children_all:
        children_all[parent].sort()

    # Exclude destination and all its ancestors (not already excluded by ^source_sha).
    excluded: set[str] = repo.rev_list_ancestors(dest_sha, source_sha) | {
        source_sha,
        dest_sha,
    }

    steps: list[Step] = []
    plan_children: dict[str, list[str]] = defaultdict(list)
    visited: set[str] = set()
    merge_commits: list[str] = []

    def dfs(node_sha: str, attach_parent: str) -> None:
        for child_sha in children_all.get(node_sha, []):
            if child_sha == dest_sha:
                continue
            if child_sha in visited:
                continue
            visited.add(child_sha)

            if child_sha in excluded:
                # Already part of destination's ancestry (e.g. an intermediate
                # commit or merge inside a merged PR): do not replay it, but
                # keep walking forward so side branches rooted here evolve onto
                # destination.
                dfs(child_sha, source_sha)
                continue

            if len(parents_map.get(child_sha, [])) > 1:
                merge_commits.append(child_sha)
                # Keep scanning descendants to report all merge commits upfront.
                dfs(child_sha, child_sha)
                continue

            plan_children[attach_parent].append(child_sha)
            steps.append(Step(commit=child_sha, parent=attach_parent))
            dfs(child_sha, child_sha)

    visited.add(source_sha)
    dfs(source_sha, source_sha)

    if merge_commits:
        subjects = repo.commit_subjects(merge_commits)
        lines = [
            "Cannot evolve: merge commit(s) found in the descendant graph:",
        ]
        for sha in merge_commits:
            subj = subjects.get(sha, "")
            lines.append(f"  - {sha[:7]} {subj}".rstrip())
        lines.append("Replaying merge commits is not supported; resolve or linearize them first.")
        raise EvolveError("\n".join(lines))

    planned_commits = {step.commit for step in steps}
    branch_updates: list[BranchUpdate] = []
    for sha, refs in sorted(commit_to_branches.items()):
        if sha in planned_commits:
            for refname in refs:
                branch_updates.append(BranchUpdate(refname=refname, old_commit=sha))
    branch_updates.sort(key=lambda u: u.refname)

    return EvolvePlan(
        source=source_sha,
        destination=dest_sha,
        destination_branch=dest_branch,
        steps=steps,
        branch_updates=branch_updates,
        children_map=dict(plan_children),
        commit_to_branches=commit_to_branches,
    )

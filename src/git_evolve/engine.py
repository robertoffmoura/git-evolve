"""Core execution engine for starting, continuing, aborting, and inspecting evolves."""

from __future__ import annotations

from dataclasses import dataclass

from .git import EvolveError, GitRepo
from .graph import BranchUpdate, EvolvePlan, Step, build_plan
from .state import EvolveState, clear_state, load_state, save_state, state_exists


@dataclass(frozen=True)
class NoOpResult:
    """Returned when there are no descendant commits to evolve."""

    plan: EvolvePlan


@dataclass(frozen=True)
class DryRunResult:
    """Returned for --dry-run without mutating the repository."""

    plan: EvolvePlan


@dataclass(frozen=True)
class ConflictResult:
    """Returned when cherry-pick stops due to merge conflicts."""

    step: Step
    unmerged_files: list[str]
    state: EvolveState


@dataclass(frozen=True)
class CompleteResult:
    """Returned when an evolve finishes and updates all refs."""

    source: str
    destination: str
    destination_branch: str | None
    replayed_count: int
    collapsed: list[str]
    updated_branches: list[tuple[BranchUpdate, str]]


@dataclass(frozen=True)
class StatusResult:
    """Current status of an active (or absent) evolve operation."""

    active: bool
    state: EvolveState | None = None
    unmerged_files: list[str] = ()  # type: ignore[assignment]
    cherry_pick_in_progress: bool = False


EvolveResult = NoOpResult | DryRunResult | ConflictResult | CompleteResult


def _resolve_dest_branch(repo: GitRepo, dest_rev: str) -> str | None:
    prefix = "refs/heads/"
    candidate = dest_rev[len(prefix) :] if dest_rev.startswith(prefix) else dest_rev
    if repo.local_branch_exists(candidate):
        return candidate
    return None


def _check_worktree_conflicts(repo: GitRepo, plan: EvolvePlan) -> None:
    other_branches = repo.worktree_checked_out_branches()
    if not other_branches:
        return

    refs_to_check = {u.refname for u in plan.branch_updates}
    if plan.destination_branch is not None:
        refs_to_check.add(f"refs/heads/{plan.destination_branch}")

    conflicts = [
        (refname, other_branches[refname])
        for refname in sorted(refs_to_check)
        if refname in other_branches
    ]
    if conflicts:
        lines = ["Cannot evolve: branch(es) checked out in another git worktree:"]
        for refname, wt_path in conflicts:
            short = refname[len("refs/heads/") :] if refname.startswith("refs/heads/") else refname
            lines.append(f"  - {short} (checked out at {wt_path})")
        raise EvolveError("\n".join(lines))


def start_evolve(
    repo: GitRepo,
    dest_rev: str,
    *,
    source_rev: str = "HEAD",
    dry_run: bool = False,
) -> EvolveResult:
    """Plan and execute (or preview) an evolve operation."""
    if state_exists(repo):
        raise EvolveError(
            "An evolve operation is already in progress. "
            "Run `git evolve --continue`, `git evolve --abort`, or `git evolve --status`."
        )

    active_op = repo.active_git_operation()
    if active_op is not None:
        raise EvolveError(
            f"Cannot start evolve while a git {active_op} operation is in progress."
        )

    if not dry_run and not repo.is_clean():
        raise EvolveError(
            "Working tree or index has uncommitted changes. "
            "Commit or stash your changes before running `git evolve`."
        )

    source_sha = repo.rev_parse_commit(source_rev)
    dest_sha = repo.rev_parse_commit(dest_rev)
    dest_branch = _resolve_dest_branch(repo, dest_rev)

    plan = build_plan(repo, source_sha, dest_sha, dest_branch)
    if not plan.steps:
        return NoOpResult(plan=plan)

    _check_worktree_conflicts(repo, plan)

    if dry_run:
        return DryRunResult(plan=plan)

    original_head = repo.rev_parse_commit("HEAD")
    original_branch = repo.current_branch()

    state = EvolveState(
        source=source_sha,
        destination=dest_sha,
        destination_branch=dest_branch,
        original_head=original_head,
        original_branch=original_branch,
        steps=list(plan.steps),
        current_index=0,
        old_to_new={source_sha: dest_sha},
        branch_updates=list(plan.branch_updates),
        collapsed=[],
    )
    save_state(repo, state)
    return _run_loop(repo, state)


def continue_evolve(repo: GitRepo) -> ConflictResult | CompleteResult:
    """Resume a paused evolve operation after resolving a conflict."""
    state = load_state(repo)

    if state.current_index >= len(state.steps):
        return _finalize(repo, state)

    step = state.steps[state.current_index]
    new_parent = state.old_to_new[step.parent]

    unmerged = repo.unmerged_files()
    if unmerged:
        files_list = "\n".join(f"  - {f}" for f in unmerged)
        raise EvolveError(
            "Unresolved merge conflicts remain:\n"
            f"{files_list}\n"
            "Resolve conflicts, stage them with `git add`, then run `git evolve --continue`."
        )

    if repo.cherry_pick_head_exists():
        if not repo.has_staged_changes():
            # Conflict was resolved such that no net changes remain -> collapse commit.
            repo.cherry_pick_abort()
            state.old_to_new[step.commit] = new_parent
            state.collapsed.append(step.commit)
            state.current_index += 1
            save_state(repo, state)
        else:
            res = repo.cherry_pick_continue()
            if res.returncode != 0:
                detail = res.stderr.strip() or res.stdout.strip() or "unknown error"
                raise EvolveError(f"Failed to continue cherry-pick: {detail}")
            new_sha = repo.rev_parse_commit("HEAD")
            state.old_to_new[step.commit] = new_sha
            state.current_index += 1
            save_state(repo, state)
    else:
        # User already ran `git cherry-pick --continue` or `git cherry-pick --skip` directly.
        if not repo.is_clean():
            raise EvolveError(
                "Working tree has uncommitted changes and no cherry-pick is in progress. "
                "Commit or stash your changes, or run `git evolve --abort`."
            )
        head_sha = repo.rev_parse_commit("HEAD")
        if head_sha == new_parent:
            # Treat as skipped / collapsed.
            state.old_to_new[step.commit] = new_parent
            state.collapsed.append(step.commit)
            state.current_index += 1
            save_state(repo, state)
        else:
            if not repo.is_ancestor(new_parent, head_sha):
                raise EvolveError(
                    f"HEAD ({head_sha[:7]}) is not a descendant of expected parent "
                    f"({new_parent[:7]}). Run `git evolve --abort` to reset safely."
                )
            state.old_to_new[step.commit] = head_sha
            state.current_index += 1
            save_state(repo, state)

    return _run_loop(repo, state)


def abort_evolve(repo: GitRepo) -> EvolveState:
    """Abort an in-progress evolve, leaving all local branches untouched."""
    state = load_state(repo)

    if repo.cherry_pick_head_exists():
        repo.cherry_pick_abort()

    if state.original_branch is not None:
        repo.checkout_branch(state.original_branch)
    else:
        repo.checkout_detach(state.original_head)

    clear_state(repo)
    return state


def status_evolve(repo: GitRepo) -> StatusResult:
    """Inspect whether an evolve operation is currently in progress."""
    if not state_exists(repo):
        return StatusResult(active=False)
    state = load_state(repo)
    return StatusResult(
        active=True,
        state=state,
        unmerged_files=repo.unmerged_files(),
        cherry_pick_in_progress=repo.cherry_pick_head_exists(),
    )


def _run_loop(repo: GitRepo, state: EvolveState) -> ConflictResult | CompleteResult:
    while state.current_index < len(state.steps):
        step = state.steps[state.current_index]
        new_parent = state.old_to_new[step.parent]

        current_head = repo.rev_parse_commit("HEAD")
        if current_head != new_parent or repo.current_branch() is not None:
            repo.checkout_detach(new_parent)

        res = repo.cherry_pick(step.commit)
        if res.returncode == 0:
            head_after = repo.rev_parse_commit("HEAD")
            if head_after == new_parent:
                state.old_to_new[step.commit] = new_parent
                state.collapsed.append(step.commit)
            else:
                state.old_to_new[step.commit] = head_after
            state.current_index += 1
            save_state(repo, state)
            continue

        unmerged = repo.unmerged_files()
        if unmerged:
            save_state(repo, state)
            return ConflictResult(step=step, unmerged_files=unmerged, state=state)

        if repo.cherry_pick_head_exists() and not repo.has_staged_changes():
            # Empty / already-applied commit: abort the pending cherry-pick and collapse.
            repo.cherry_pick_abort()
            state.old_to_new[step.commit] = new_parent
            state.collapsed.append(step.commit)
            state.current_index += 1
            save_state(repo, state)
            continue

        save_state(repo, state)
        detail = res.stderr.strip() or res.stdout.strip() or f"exit code {res.returncode}"
        raise EvolveError(
            f"Unexpected error cherry-picking {step.commit[:7]}: {detail}\n"
            "Fix the issue and run `git evolve --continue`, or run `git evolve --abort`."
        )

    return _finalize(repo, state)


def _finalize(repo: GitRepo, state: EvolveState) -> CompleteResult:
    ref_updates: list[tuple[str, str, str]] = []
    updated_branches: list[tuple[BranchUpdate, str]] = []

    for branch_update in state.branch_updates:
        new_sha = state.old_to_new[branch_update.old_commit]
        updated_branches.append((branch_update, new_sha))
        if new_sha != branch_update.old_commit:
            ref_updates.append((branch_update.refname, new_sha, branch_update.old_commit))

    repo.update_refs_atomic(ref_updates)

    if state.destination_branch is not None:
        repo.checkout_branch(state.destination_branch)
    else:
        repo.checkout_detach(state.destination)

    clear_state(repo)

    replayed_count = len(state.steps) - len(state.collapsed)
    return CompleteResult(
        source=state.source,
        destination=state.destination,
        destination_branch=state.destination_branch,
        replayed_count=replayed_count,
        collapsed=list(state.collapsed),
        updated_branches=updated_branches,
    )

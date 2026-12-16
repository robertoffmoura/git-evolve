"""Command-line interface for git-evolve."""

from __future__ import annotations

import argparse
import sys
from typing import Sequence

from . import __version__
from .engine import (
    CompleteResult,
    ConflictResult,
    DryRunResult,
    NoOpResult,
    abort_evolve,
    continue_evolve,
    start_evolve,
    status_evolve,
)
from .git import EvolveError, GitRepo
from .graph import EvolvePlan


def _format_ref_label(sha: str, branch: str | None) -> str:
    if branch:
        return f"{sha[:7]} ({branch})"
    return sha[:7]


def _render_plan_tree(repo: GitRepo, plan: EvolvePlan) -> str:
    all_shas = [step.commit for step in plan.steps]
    subjects = repo.commit_subjects(all_shas)

    dest_label = _format_ref_label(plan.destination, plan.destination_branch)
    lines = [
        f"Evolving descendants of {plan.source[:7]} onto {dest_label}:",
        "",
        f"Commits to replay ({len(plan.steps)}):",
        f"  {plan.source[:7]} -> {dest_label} (base)",
    ]

    def walk(parent_sha: str, prefix: str) -> None:
        children = plan.children_map.get(parent_sha, [])
        for idx, child_sha in enumerate(children):
            is_last = idx == len(children) - 1
            connector = "└── " if is_last else "├── "
            subject = subjects.get(child_sha, "")
            branches = [
                ref[len("refs/heads/") :] if ref.startswith("refs/heads/") else ref
                for ref in plan.commit_to_branches.get(child_sha, [])
            ]
            branch_tag = ""
            if len(branches) == 1:
                branch_tag = f" [branch: {branches[0]}]"
            elif len(branches) > 1:
                branch_tag = f" [branches: {', '.join(branches)}]"
            lines.append(f"  {prefix}{connector}{child_sha[:7]} {subject}{branch_tag}")
            child_prefix = prefix + ("    " if is_last else "│   ")
            walk(child_sha, child_prefix)

    walk(plan.source, "")

    if plan.branch_updates:
        lines.append("")
        lines.append(f"Branches to update ({len(plan.branch_updates)}):")
        names = ", ".join(u.short_name for u in plan.branch_updates)
        lines.append(f"  {names}")

    return "\n".join(lines)


def _print_result(repo: GitRepo, result: NoOpResult | DryRunResult | ConflictResult | CompleteResult) -> int:
    if isinstance(result, NoOpResult):
        dest_label = _format_ref_label(result.plan.destination, result.plan.destination_branch)
        print(f"No local descendant commits of {result.plan.source[:7]} to evolve onto {dest_label}.")
        return 0

    if isinstance(result, DryRunResult):
        print(_render_plan_tree(repo, result.plan))
        print("\n(dry run: no changes made)")
        return 0

    if isinstance(result, ConflictResult):
        subject = repo.commit_subject(result.step.commit)
        idx = result.state.current_index + 1
        total = len(result.state.steps)
        print(
            f"Conflict while cherry-picking commit {idx}/{total}: "
            f"{result.step.commit[:7]} {subject}",
            file=sys.stderr,
        )
        print("Unmerged files:", file=sys.stderr)
        for path in result.unmerged_files:
            print(f"  - {path}", file=sys.stderr)
        print(
            "\nResolve conflicts, stage with `git add <files>`, then run:\n"
            "  git evolve --continue\n"
            "Or cancel and restore everything with:\n"
            "  git evolve --abort",
            file=sys.stderr,
        )
        return 1

    # CompleteResult
    dest_label = _format_ref_label(result.destination, result.destination_branch)
    summary = (
        f"Evolved {result.replayed_count} commit(s) onto {dest_label}"
    )
    if result.collapsed:
        summary += f" ({len(result.collapsed)} empty/already-applied commit(s) collapsed)"
    print(summary + ".")

    if result.collapsed:
        subjects = repo.commit_subjects(result.collapsed)
        print("Collapsed commits:")
        for sha in result.collapsed:
            print(f"  - {sha[:7]} {subjects.get(sha, '')}".rstrip())

    if result.updated_branches:
        print("Updated branches:")
        for update, new_sha in result.updated_branches:
            print(f"  - {update.short_name}: {update.old_commit[:7]} -> {new_sha[:7]}")

    if result.destination_branch:
        print(f"Checked out branch '{result.destination_branch}'.")
    else:
        print(f"HEAD is now detached at {result.destination[:7]}.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="git-evolve",
        description=(
            "Rebase all local-branch descendants of a commit onto a destination commit "
            "(Git equivalent of Mercurial's `hg evolve`)."
        ),
    )
    parser.add_argument(
        "destination",
        nargs="?",
        help="Destination commit, branch, or ref to rebase descendants onto.",
    )
    parser.add_argument(
        "-s",
        "--source",
        default="HEAD",
        help="Source commit whose descendants will be evolved (default: HEAD).",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="Preview the commits and branches to evolve without modifying the repository.",
    )
    parser.add_argument(
        "--continue",
        dest="continue_op",
        action="store_true",
        help="Continue an in-progress evolve after resolving conflicts.",
    )
    parser.add_argument(
        "--abort",
        action="store_true",
        help="Abort an in-progress evolve and restore the repository to its original state.",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Show the status of an in-progress evolve operation.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def main(argv: Sequence[str] | None = None, *, cwd: str | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    mode_flags = [args.continue_op, args.abort, args.status]
    if sum(bool(f) for f in mode_flags) > 1:
        parser.error("Options --continue, --abort, and --status are mutually exclusive.")

    if any(mode_flags):
        if args.destination is not None or args.dry_run or args.source != "HEAD":
            parser.error(
                "Cannot combine --continue, --abort, or --status with destination, --source, or --dry-run."
            )
    elif args.destination is None:
        parser.error("A destination commit/branch is required (or use --continue / --abort / --status).")

    repo = GitRepo(cwd=cwd)

    try:
        if args.status:
            status = status_evolve(repo)
            if not status.active or status.state is None:
                print("No evolve operation in progress.")
                return 0
            st = status.state
            dest_label = _format_ref_label(st.destination, st.destination_branch)
            print(f"Evolve in progress: {st.source[:7]} -> {dest_label}")
            print(f"Progress: {st.current_index}/{len(st.steps)} commit(s) processed")
            if st.collapsed:
                print(f"Collapsed so far: {len(st.collapsed)}")
            if st.current_index < len(st.steps):
                curr = st.steps[st.current_index]
                subj = repo.commit_subject(curr.commit)
                print(f"Current commit: {curr.commit[:7]} {subj}")
            if status.unmerged_files:
                print("Unmerged files:")
                for path in status.unmerged_files:
                    print(f"  - {path}")
            return 0

        if args.abort:
            st = abort_evolve(repo)
            target = st.original_branch or st.original_head[:7]
            print(f"Evolve aborted. Restored HEAD to {target}; no branches were modified.")
            return 0

        if args.continue_op:
            result = continue_evolve(repo)
            return _print_result(repo, result)

        result = start_evolve(
            repo,
            args.destination,
            source_rev=args.source,
            dry_run=args.dry_run,
        )
        return _print_result(repo, result)

    except EvolveError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Command-line interface for git-evolve."""

from __future__ import annotations

import argparse
import os
import sys
from typing import IO, Sequence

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

_RESET = "\x1b[0m"


def _should_use_color(mode: str, stream: IO[str]) -> bool:
    if mode == "always":
        return True
    if mode == "never":
        return False
    if os.environ.get("NO_COLOR"):
        return False
    for force_var in ("FORCE_COLOR", "CLICOLOR_FORCE"):
        val = os.environ.get(force_var)
        if val and val != "0":
            return True
    if os.environ.get("TERM") == "dumb":
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(isatty and isatty())


class _Styler:
    """Zero-dependency ANSI color helper matching Git's terminal palette."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"\x1b[{code}m{text}{_RESET}"

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def sha(self, text: str) -> str:
        return self._wrap("33", text)

    def new_sha(self, text: str) -> str:
        return self._wrap("1;33", text)

    def branch(self, text: str) -> str:
        return self._wrap("1;32", text)

    def head(self, text: str) -> str:
        return self._wrap("1;36", text)

    def cmd(self, text: str) -> str:
        return self._wrap("36", text)

    def error(self, text: str) -> str:
        return self._wrap("1;31", text)

    def red(self, text: str) -> str:
        return self._wrap("31", text)

    def warn(self, text: str) -> str:
        return self._wrap("1;33", text)


def _format_ref_label(sha: str, branch: str | None, style: _Styler, *, highlight: bool = True) -> str:
    sha_txt = style.new_sha(sha[:7]) if highlight else style.sha(sha[:7])
    if branch:
        return f"{sha_txt} ({style.branch(branch)})"
    return sha_txt


def _render_plan_tree(repo: GitRepo, plan: EvolvePlan, style: _Styler) -> str:
    all_shas = [step.commit for step in plan.steps]
    subjects = repo.commit_subjects(all_shas)

    dest_label = _format_ref_label(plan.destination, plan.destination_branch, style)
    lines = [
        f"{style.bold('Evolving descendants of')} {style.sha(plan.source[:7])} {style.bold('onto')} {dest_label}:",
        "",
        style.dim(f"Commits to replay ({len(plan.steps)}):"),
        f"  {style.sha(plan.source[:7])} {style.dim('->')} {dest_label} {style.dim('(base)')}",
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
                branch_tag = f" {style.dim('[branch:')} {style.branch(branches[0])}{style.dim(']')}"
            elif len(branches) > 1:
                colored = ", ".join(style.branch(b) for b in branches)
                branch_tag = f" {style.dim('[branches:')} {colored}{style.dim(']')}"
            tree_gutter = style.dim(f"  {prefix}{connector}")
            lines.append(f"{tree_gutter}{style.sha(child_sha[:7])} {subject}{branch_tag}")
            child_prefix = prefix + ("    " if is_last else "│   ")
            walk(child_sha, child_prefix)

    walk(plan.source, "")

    if plan.branch_updates:
        lines.append("")
        lines.append(style.dim(f"Branches to update ({len(plan.branch_updates)}):"))
        names = ", ".join(style.branch(u.short_name) for u in plan.branch_updates)
        lines.append(f"  {names}")

    return "\n".join(lines)


def _print_result(
    repo: GitRepo,
    result: NoOpResult | DryRunResult | ConflictResult | CompleteResult,
    out_style: _Styler,
    err_style: _Styler,
) -> int:
    if isinstance(result, NoOpResult):
        dest_label = _format_ref_label(result.plan.destination, result.plan.destination_branch, out_style)
        print(
            f"No local descendant commits of {out_style.sha(result.plan.source[:7])} "
            f"to evolve onto {dest_label}."
        )
        return 0

    if isinstance(result, DryRunResult):
        print(_render_plan_tree(repo, result.plan, out_style))
        print(f"\n{out_style.dim('(dry run: no changes made)')}")
        return 0

    if isinstance(result, ConflictResult):
        subject = repo.commit_subject(result.step.commit)
        idx = result.state.current_index + 1
        total = len(result.state.steps)
        print(
            f"{err_style.error(f'Conflict while cherry-picking commit {idx}/{total}:')} "
            f"{err_style.new_sha(result.step.commit[:7])} {subject}",
            file=sys.stderr,
        )
        print(err_style.dim("Unmerged files:"), file=sys.stderr)
        for path in result.unmerged_files:
            print(f"{err_style.dim('  - ')}{err_style.red(path)}", file=sys.stderr)
        print(
            f"\nResolve conflicts, stage with `{err_style.cmd('git add <files>')}`, then run:\n"
            f"  {err_style.cmd('git evolve --continue')}\n"
            "Or cancel and restore everything with:\n"
            f"  {err_style.cmd('git evolve --abort')}",
            file=sys.stderr,
        )
        return 1

    # CompleteResult
    dest_label = _format_ref_label(result.destination, result.destination_branch, out_style)
    summary = (
        f"{out_style.bold(f'Evolved {result.replayed_count} commit(s) onto')} {dest_label}"
    )
    if result.collapsed:
        collapsed_note = f"({len(result.collapsed)} empty/already-applied commit(s) collapsed)"
        summary += f" {out_style.dim(collapsed_note)}"
    print(summary + ".")

    if result.collapsed:
        subjects = repo.commit_subjects(result.collapsed)
        print(out_style.dim("Collapsed commits:"))
        for sha in result.collapsed:
            subj = subjects.get(sha, "")
            suffix = f" {subj}" if subj else ""
            print(f"{out_style.dim('  - ')}{out_style.sha(sha[:7])}{suffix}")

    if result.updated_branches:
        print(out_style.dim("Updated branches:"))
        for update, new_sha in result.updated_branches:
            print(
                f"{out_style.dim('  - ')}{out_style.branch(update.short_name)}: "
                f"{out_style.sha(update.old_commit[:7])}{out_style.dim(' -> ')}"
                f"{out_style.new_sha(new_sha[:7])}"
            )

    if result.destination_branch:
        print(f"Checked out branch '{out_style.branch(result.destination_branch)}'.")
    else:
        print(f"{out_style.head('HEAD')} is now detached at {out_style.new_sha(result.destination[:7])}.")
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
        "--color",
        choices=["auto", "always", "never"],
        default="auto",
        help="Colorize terminal output (default: auto; respects NO_COLOR and FORCE_COLOR).",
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

    out_style = _Styler(_should_use_color(args.color, sys.stdout))
    err_style = _Styler(_should_use_color(args.color, sys.stderr))
    repo = GitRepo(cwd=cwd)

    try:
        if args.status:
            status = status_evolve(repo)
            if not status.active or status.state is None:
                print("No evolve operation in progress.")
                return 0
            st = status.state
            dest_label = _format_ref_label(st.destination, st.destination_branch, out_style)
            print(
                f"{out_style.bold('Evolve in progress:')} "
                f"{out_style.sha(st.source[:7])}{out_style.dim(' -> ')}{dest_label}"
            )
            print(f"{out_style.dim('Progress:')} {st.current_index}/{len(st.steps)} commit(s) processed")
            if st.collapsed:
                print(f"{out_style.dim('Collapsed so far:')} {len(st.collapsed)}")
            if st.current_index < len(st.steps):
                curr = st.steps[st.current_index]
                subj = repo.commit_subject(curr.commit)
                print(f"{out_style.dim('Current commit:')} {out_style.new_sha(curr.commit[:7])} {subj}")
            if status.unmerged_files:
                print(out_style.dim("Unmerged files:"))
                for path in status.unmerged_files:
                    print(f"{out_style.dim('  - ')}{out_style.red(path)}")
            return 0

        if args.abort:
            st = abort_evolve(repo)
            target = (
                out_style.branch(st.original_branch)
                if st.original_branch
                else out_style.new_sha(st.original_head[:7])
            )
            print(
                f"{out_style.warn('Evolve aborted.')} "
                f"Restored {out_style.head('HEAD')} to {target}; no branches were modified."
            )
            return 0

        if args.continue_op:
            result = continue_evolve(repo)
            return _print_result(repo, result, out_style, err_style)

        result = start_evolve(
            repo,
            args.destination,
            source_rev=args.source,
            dry_run=args.dry_run,
        )
        return _print_result(repo, result, out_style, err_style)

    except EvolveError as exc:
        print(f"{err_style.error('error:')} {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

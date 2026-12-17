"""End-to-end and unit tests for git-evolve using real temporary Git repositories."""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from git_evolve.cli import main as cli_main
from git_evolve.git import GitRepo
from git_evolve.state import state_exists


class TempGitRepoMixin:
    """Helper to create and manipulate real temporary Git repositories."""

    def create_repo(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo_path = Path(tmp.name) / "repo"
        repo_path.mkdir()
        self.git(repo_path, "init", "-b", "main")
        self.git(repo_path, "config", "user.name", "Test User")
        self.git(repo_path, "config", "user.email", "test@example.com")
        self.git(repo_path, "config", "commit.gpgsign", "false")
        return repo_path

    def git(self, repo: Path, *args: str, env_extra: dict[str, str] | None = None) -> str:
        env = os.environ.copy()
        env.setdefault("GIT_TERMINAL_PROMPT", "0")
        if env_extra:
            env.update(env_extra)
        proc = subprocess.run(
            ["git", *args],
            cwd=str(repo),
            text=True,
            capture_output=True,
            env=env,
        )
        if proc.returncode != 0:
            raise AssertionError(
                f"git {' '.join(args)} failed (code {proc.returncode}):\n"
                f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
            )
        return proc.stdout.strip()

    def commit_file(
        self,
        repo: Path,
        filename: str,
        content: str,
        message: str,
        *,
        author_name: str | None = None,
        author_email: str | None = None,
    ) -> str:
        path = repo / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        self.git(repo, "add", filename)
        env_extra: dict[str, str] = {}
        if author_name:
            env_extra["GIT_AUTHOR_NAME"] = author_name
        if author_email:
            env_extra["GIT_AUTHOR_EMAIL"] = author_email
        self.git(repo, "commit", "-m", message, env_extra=env_extra or None)
        return self.git(repo, "rev-parse", "HEAD")

    def run_cli(self, repo: Path, *argv: str) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(list(argv), cwd=str(repo))
        return code, out.getvalue(), err.getvalue()

    def parent_chain(self, repo: Path, rev: str) -> list[str]:
        output = self.git(repo, "rev-list", "--first-parent", rev)
        return [line.strip() for line in output.splitlines() if line.strip()]

    def subjects_along(self, repo: Path, rev: str) -> list[str]:
        output = self.git(repo, "log", "--format=%s", rev)
        return [line.strip() for line in output.splitlines() if line.strip()]


class TestGitEvolve(TempGitRepoMixin, unittest.TestCase):
    def _build_stackoverflow_dag(self, repo: Path) -> dict[str, str]:
        """Build:
             B' (branch-b-prime)
            /
        A---B (branch-b-old)---C (branch-c)---D (branch-d)
                                \
                                 E---F (branch-f)---G (branch-g, branch-g-copy)
                                      \
                                       H (branch-h)
        """
        shas: dict[str, str] = {}
        shas["A"] = self.commit_file(repo, "a.txt", "A\n", "Commit A")
        shas["B"] = self.commit_file(repo, "b.txt", "B original\n", "Commit B")
        self.git(repo, "branch", "branch-b-old", shas["B"])

        shas["C"] = self.commit_file(
            repo,
            "c.txt",
            "C\n",
            "Commit C",
            author_name="Alice Dev",
            author_email="alice@example.com",
        )
        self.git(repo, "branch", "branch-c", shas["C"])

        shas["D"] = self.commit_file(repo, "d.txt", "D\n", "Commit D")
        self.git(repo, "branch", "branch-d", shas["D"])

        self.git(repo, "checkout", "--detach", shas["C"])
        shas["E"] = self.commit_file(repo, "e.txt", "E\n", "Commit E")
        shas["F"] = self.commit_file(repo, "f.txt", "F\n", "Commit F")
        self.git(repo, "branch", "branch-f", shas["F"])

        shas["G"] = self.commit_file(repo, "g.txt", "G\n", "Commit G")
        self.git(repo, "branch", "branch-g", shas["G"])
        self.git(repo, "branch", "branch-g-copy", shas["G"])

        self.git(repo, "checkout", "--detach", shas["F"])
        shas["H"] = self.commit_file(repo, "h.txt", "H\n", "Commit H")
        self.git(repo, "branch", "branch-h", shas["H"])

        # Create amended B' on top of A
        self.git(repo, "checkout", "-b", "branch-b-prime", shas["A"])
        shas["B'"] = self.commit_file(repo, "b.txt", "B amended\n", "Commit B amended")
        return shas

    def test_branching_dag_evolve(self) -> None:
        repo = self.create_repo()
        shas = self._build_stackoverflow_dag(repo)

        # Check out source B and run `git evolve branch-b-prime`
        self.git(repo, "checkout", "--detach", shas["B"])
        code, stdout, stderr = self.run_cli(repo, "branch-b-prime")
        self.assertEqual(code, 0, msg=f"stderr={stderr}\nstdout={stdout}")
        self.assertFalse(state_exists(GitRepo(repo)))

        # HEAD should be checked out on branch-b-prime
        self.assertEqual(self.git(repo, "symbolic-ref", "--short", "HEAD"), "branch-b-prime")
        self.assertEqual(self.git(repo, "rev-parse", "HEAD"), shas["B'"])

        # Branch pointing directly to source B must NOT move
        self.assertEqual(self.git(repo, "rev-parse", "branch-b-old"), shas["B"])

        # Verify commit graph topology
        c_new = self.git(repo, "rev-parse", "branch-c")
        d_new = self.git(repo, "rev-parse", "branch-d")
        f_new = self.git(repo, "rev-parse", "branch-f")
        g_new = self.git(repo, "rev-parse", "branch-g")
        g_copy_new = self.git(repo, "rev-parse", "branch-g-copy")
        h_new = self.git(repo, "rev-parse", "branch-h")

        self.assertEqual(g_new, g_copy_new)
        self.assertEqual(self.parent_chain(repo, d_new), [d_new, c_new, shas["B'"], shas["A"]])

        e_new = self.git(repo, "rev-parse", f"{f_new}^")
        self.assertEqual(
            self.parent_chain(repo, g_new),
            [g_new, f_new, e_new, c_new, shas["B'"], shas["A"]],
        )
        self.assertEqual(
            self.parent_chain(repo, h_new),
            [h_new, f_new, e_new, c_new, shas["B'"], shas["A"]],
        )

        # Verify file content on H' includes amended B' and all ancestor files
        self.assertEqual(self.git(repo, "show", f"{h_new}:b.txt"), "B amended")
        self.assertEqual(self.git(repo, "show", f"{h_new}:h.txt"), "H")

        # Verify author metadata was preserved on C'
        self.assertEqual(
            self.git(repo, "show", "-s", "--format=%an <%ae>", c_new),
            "Alice Dev <alice@example.com>",
        )

    def test_checkout_detached_when_destination_is_commit_hash(self) -> None:
        repo = self.create_repo()
        shas = self._build_stackoverflow_dag(repo)

        self.git(repo, "checkout", "--detach", shas["B"])
        code, stdout, stderr = self.run_cli(repo, shas["B'"])
        self.assertEqual(code, 0, msg=stderr)

        # HEAD should be detached at B'
        self.assertIsNone(GitRepo(repo).current_branch())
        self.assertEqual(self.git(repo, "rev-parse", "HEAD"), shas["B'"])
        self.assertIn("HEAD is now detached", stdout)

    def test_loop_prevention_when_destination_is_descendant_of_source(self) -> None:
        repo = self.create_repo()
        a = self.commit_file(repo, "a.txt", "A\n", "A")
        b = self.commit_file(repo, "b.txt", "B\n", "B")

        # B -> B' -> X (destination B' is a child of B, and X is already on B')
        self.git(repo, "checkout", "-b", "dest-branch", b)
        b_prime = self.commit_file(repo, "bp.txt", "B'\n", "B'")
        self.git(repo, "checkout", "-b", "branch-x", b_prime)
        x = self.commit_file(repo, "x.txt", "X\n", "X")

        # B -> C -> D (should evolve onto B')
        self.git(repo, "checkout", "-b", "branch-d", b)
        self.commit_file(repo, "c.txt", "C\n", "C")
        self.commit_file(repo, "d.txt", "D\n", "D")

        self.git(repo, "checkout", "--detach", b)
        code, stdout, stderr = self.run_cli(repo, "dest-branch")
        self.assertEqual(code, 0, msg=f"stderr={stderr}\nstdout={stdout}")

        # X and dest-branch must remain untouched
        self.assertEqual(self.git(repo, "rev-parse", "dest-branch"), b_prime)
        self.assertEqual(self.git(repo, "rev-parse", "branch-x"), x)

        # branch-d must now sit on top of B' -> B -> A
        self.assertEqual(
            self.subjects_along(repo, "branch-d"),
            ["D", "C", "B'", "B", "A"],
        )

    def test_empty_already_applied_commit_collapses(self) -> None:
        repo = self.create_repo()
        a = self.commit_file(repo, "a.txt", "A\n", "A")
        b = self.commit_file(repo, "b.txt", "B\n", "B")
        c = self.commit_file(repo, "c.txt", "C folded\n", "C")
        self.git(repo, "branch", "branch-c", c)
        self.commit_file(repo, "d.txt", "D\n", "D")
        self.git(repo, "branch", "branch-d", "HEAD")

        self.git(repo, "checkout", "-b", "branch-e", c)
        self.commit_file(repo, "e.txt", "E\n", "E")

        # Create B' on A that already contains both B and C's changes
        self.git(repo, "checkout", "-b", "dest-bprime", a)
        self.commit_file(repo, "b.txt", "B\n", "B'")
        (repo / "c.txt").write_text("C folded\n", encoding="utf-8")
        self.git(repo, "add", "c.txt")
        self.git(repo, "commit", "--amend", "-m", "B' with C folded in")
        b_prime = self.git(repo, "rev-parse", "HEAD")

        self.git(repo, "checkout", "--detach", b)
        code, stdout, stderr = self.run_cli(repo, "dest-bprime")
        self.assertEqual(code, 0, msg=f"stderr={stderr}\nstdout={stdout}")
        self.assertIn("collapsed", stdout.lower())

        # branch-c should collapse directly onto B'
        self.assertEqual(self.git(repo, "rev-parse", "branch-c"), b_prime)

        # D' and E' should have B' as their direct parent
        d_new = self.git(repo, "rev-parse", "branch-d")
        e_new = self.git(repo, "rev-parse", "branch-e")
        self.assertEqual(self.git(repo, "rev-parse", f"{d_new}^"), b_prime)
        self.assertEqual(self.git(repo, "rev-parse", f"{e_new}^"), b_prime)
        self.assertEqual(self.subjects_along(repo, "branch-d"), ["D", "B' with C folded in", "A"])
        self.assertEqual(self.subjects_along(repo, "branch-e"), ["E", "B' with C folded in", "A"])

    def test_conflict_resolve_and_continue(self) -> None:
        repo = self.create_repo()
        a = self.commit_file(repo, "shared.txt", "base\n", "A")
        b = self.commit_file(repo, "b.txt", "B\n", "B")

        c = self.commit_file(repo, "shared.txt", "from C\n", "C")
        self.git(repo, "branch", "branch-c", c)
        d = self.commit_file(repo, "d.txt", "D\n", "D")
        self.git(repo, "branch", "branch-d", d)

        self.git(repo, "checkout", "-b", "branch-e", c)
        e = self.commit_file(repo, "e.txt", "E\n", "E")

        # B' edits shared.txt in a conflicting way
        self.git(repo, "checkout", "-b", "dest", a)
        b_prime = self.commit_file(repo, "shared.txt", "from B'\n", "B'")

        self.git(repo, "checkout", "--detach", b)
        code, stdout, stderr = self.run_cli(repo, "dest")
        self.assertEqual(code, 1)
        self.assertIn("shared.txt", stderr)
        self.assertTrue(state_exists(GitRepo(repo)))

        # No branches should have moved while paused
        self.assertEqual(self.git(repo, "rev-parse", "branch-c"), c)
        self.assertEqual(self.git(repo, "rev-parse", "branch-d"), d)
        self.assertEqual(self.git(repo, "rev-parse", "branch-e"), e)

        # --status should report the active conflict
        st_code, st_out, _ = self.run_cli(repo, "--status")
        self.assertEqual(st_code, 0)
        self.assertIn("shared.txt", st_out)

        # --continue before resolving must fail
        early_code, _, early_err = self.run_cli(repo, "--continue")
        self.assertEqual(early_code, 1)
        self.assertIn("Unresolved merge conflicts", early_err)

        # Resolve conflict and continue
        (repo / "shared.txt").write_text("resolved B' + C\n", encoding="utf-8")
        self.git(repo, "add", "shared.txt")

        code2, stdout2, stderr2 = self.run_cli(repo, "--continue")
        self.assertEqual(code2, 0, msg=f"stderr={stderr2}\nstdout={stdout2}")
        self.assertFalse(state_exists(GitRepo(repo)))

        self.assertEqual(self.git(repo, "symbolic-ref", "--short", "HEAD"), "dest")
        self.assertEqual(self.git(repo, "show", "branch-d:shared.txt"), "resolved B' + C")
        self.assertEqual(self.git(repo, "show", "branch-e:shared.txt"), "resolved B' + C")
        c_new = self.git(repo, "rev-parse", "branch-c")
        self.assertEqual(self.git(repo, "rev-parse", f"{c_new}^"), b_prime)

    def test_conflict_manual_git_cherry_pick_continue(self) -> None:
        repo = self.create_repo()
        a = self.commit_file(repo, "shared.txt", "base\n", "A")
        b = self.commit_file(repo, "b.txt", "B\n", "B")
        self.commit_file(repo, "shared.txt", "from C\n", "C")
        self.commit_file(repo, "d.txt", "D\n", "D")
        self.git(repo, "branch", "branch-d", "HEAD")

        self.git(repo, "checkout", "-b", "dest", a)
        self.commit_file(repo, "shared.txt", "from B'\n", "B'")

        self.git(repo, "checkout", "--detach", b)
        code, _, _ = self.run_cli(repo, "dest")
        self.assertEqual(code, 1)

        # User resolves AND runs git cherry-pick --continue manually
        (repo / "shared.txt").write_text("manual resolution\n", encoding="utf-8")
        self.git(repo, "add", "shared.txt")
        self.git(repo, "-c", "core.editor=true", "cherry-pick", "--continue")

        # Now `git evolve --continue` should pick up cleanly
        code2, _, stderr2 = self.run_cli(repo, "--continue")
        self.assertEqual(code2, 0, msg=stderr2)
        self.assertEqual(self.git(repo, "show", "branch-d:shared.txt"), "manual resolution")
        self.assertEqual(self.subjects_along(repo, "branch-d"), ["D", "C", "B'", "A"])

    def test_conflict_resolved_to_empty_collapses(self) -> None:
        repo = self.create_repo()
        a = self.commit_file(repo, "shared.txt", "base\n", "A")
        b = self.commit_file(repo, "b.txt", "B\n", "B")
        c = self.commit_file(repo, "shared.txt", "from C\n", "C")
        self.git(repo, "branch", "branch-c", c)
        self.commit_file(repo, "d.txt", "D\n", "D")
        self.git(repo, "branch", "branch-d", "HEAD")

        self.git(repo, "checkout", "-b", "dest", a)
        b_prime = self.commit_file(repo, "shared.txt", "from B'\n", "B'")

        self.git(repo, "checkout", "--detach", b)
        code, _, _ = self.run_cli(repo, "dest")
        self.assertEqual(code, 1)

        # Resolve keeping B' (ours) -> net diff is empty
        (repo / "shared.txt").write_text("from B'\n", encoding="utf-8")
        self.git(repo, "add", "shared.txt")

        code2, stdout2, stderr2 = self.run_cli(repo, "--continue")
        self.assertEqual(code2, 0, msg=f"stderr={stderr2}\nstdout={stdout2}")
        self.assertIn("collapsed", stdout2.lower())

        self.assertEqual(self.git(repo, "rev-parse", "branch-c"), b_prime)
        d_new = self.git(repo, "rev-parse", "branch-d")
        self.assertEqual(self.git(repo, "rev-parse", f"{d_new}^"), b_prime)

    def test_conflict_and_abort_restores_all_branches_and_head(self) -> None:
        repo = self.create_repo()
        a = self.commit_file(repo, "shared.txt", "base\n", "A")
        b = self.commit_file(repo, "b.txt", "B\n", "B")
        self.git(repo, "branch", "branch-b", b)

        # Branch 1 (no conflict)
        self.git(repo, "checkout", "-b", "branch-clean", b)
        clean_tip = self.commit_file(repo, "clean.txt", "clean\n", "Clean commit")

        # Branch 2 (conflicts with B')
        self.git(repo, "checkout", "-b", "branch-conflict", b)
        conflict_tip = self.commit_file(repo, "shared.txt", "conflict\n", "Conflict commit")

        # Destination B'
        self.git(repo, "checkout", "-b", "dest", a)
        self.commit_file(repo, "shared.txt", "dest edit\n", "B'")

        # Start from branch-b
        self.git(repo, "checkout", "branch-b")
        code, _, _ = self.run_cli(repo, "dest")
        self.assertEqual(code, 1)
        self.assertTrue(state_exists(GitRepo(repo)))

        abort_code, abort_out, abort_err = self.run_cli(repo, "--abort")
        self.assertEqual(abort_code, 0, msg=abort_err)
        self.assertIn("aborted", abort_out.lower())
        self.assertFalse(state_exists(GitRepo(repo)))
        self.assertFalse(GitRepo(repo).cherry_pick_head_exists())

        # Original branch & all descendant branches are 100% unchanged
        self.assertEqual(self.git(repo, "symbolic-ref", "--short", "HEAD"), "branch-b")
        self.assertEqual(self.git(repo, "rev-parse", "branch-b"), b)
        self.assertEqual(self.git(repo, "rev-parse", "branch-clean"), clean_tip)
        self.assertEqual(self.git(repo, "rev-parse", "branch-conflict"), conflict_tip)

    def test_merge_commit_aborts_upfront(self) -> None:
        repo = self.create_repo()
        a = self.commit_file(repo, "a.txt", "A\n", "A")
        b = self.commit_file(repo, "b.txt", "B\n", "B")

        self.git(repo, "checkout", "-b", "left", b)
        self.commit_file(repo, "left.txt", "left\n", "Left")

        self.git(repo, "checkout", "-b", "right", b)
        self.commit_file(repo, "right.txt", "right\n", "Right")

        self.git(repo, "merge", "--no-ff", "left", "-m", "Merge left into right")
        merge_sha = self.git(repo, "rev-parse", "HEAD")

        self.git(repo, "checkout", "-b", "dest", a)
        self.commit_file(repo, "b.txt", "B'\n", "B'")

        self.git(repo, "checkout", "--detach", b)
        code, _, stderr = self.run_cli(repo, "dest")
        self.assertEqual(code, 1)
        self.assertIn("merge commit", stderr.lower())
        self.assertIn(merge_sha[:7], stderr)
        self.assertFalse(state_exists(GitRepo(repo)))
        self.assertEqual(self.git(repo, "rev-parse", "right"), merge_sha)

    def test_dirty_working_tree_rejected(self) -> None:
        repo = self.create_repo()
        a = self.commit_file(repo, "a.txt", "A\n", "A")
        b = self.commit_file(repo, "b.txt", "B\n", "B")
        self.git(repo, "checkout", "-b", "branch-c", b)
        self.commit_file(repo, "c.txt", "C\n", "C")
        self.git(repo, "checkout", "-b", "dest", a)
        self.commit_file(repo, "b.txt", "B'\n", "B'")

        self.git(repo, "checkout", "--detach", b)
        (repo / "a.txt").write_text("dirty\n", encoding="utf-8")

        code, _, stderr = self.run_cli(repo, "dest")
        self.assertEqual(code, 1)
        self.assertIn("uncommitted changes", stderr.lower())

    def test_dry_run_makes_no_mutations(self) -> None:
        repo = self.create_repo()
        shas = self._build_stackoverflow_dag(repo)

        self.git(repo, "checkout", "--detach", shas["B"])
        code, stdout, stderr = self.run_cli(repo, "branch-b-prime", "--dry-run")
        self.assertEqual(code, 0, msg=stderr)
        self.assertIn("dry run", stdout.lower())
        self.assertIn("branch-d", stdout)
        self.assertIn("branch-g", stdout)
        self.assertIn("branch-h", stdout)

        # Nothing changed
        self.assertFalse(state_exists(GitRepo(repo)))
        self.assertEqual(self.git(repo, "rev-parse", "HEAD"), shas["B"])
        self.assertEqual(self.git(repo, "rev-parse", "branch-d"), shas["D"])
        self.assertEqual(self.git(repo, "rev-parse", "branch-h"), shas["H"])

    def test_worktree_conflict_rejected(self) -> None:
        repo = self.create_repo()
        shas = self._build_stackoverflow_dag(repo)

        wt_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(wt_tmp.cleanup)
        wt_path = Path(wt_tmp.name) / "other-wt"
        self.git(repo, "worktree", "add", str(wt_path), "branch-d")

        self.git(repo, "checkout", "--detach", shas["B"])
        code, _, stderr = self.run_cli(repo, "branch-b-prime")
        self.assertEqual(code, 1)
        self.assertIn("worktree", stderr.lower())
        self.assertIn("branch-d", stderr)
        self.assertFalse(state_exists(GitRepo(repo)))
        self.assertEqual(self.git(repo, "rev-parse", "branch-d"), shas["D"])

    def test_source_flag_and_noop_and_remote_refs_ignored(self) -> None:
        repo = self.create_repo()
        a = self.commit_file(repo, "a.txt", "A\n", "A")
        b = self.commit_file(repo, "b.txt", "B\n", "B")

        # Create a commit only pointed to by a remote-tracking ref (no local branch)
        self.git(repo, "checkout", "--detach", b)
        remote_only = self.commit_file(repo, "remote.txt", "R\n", "Remote only")
        self.git(repo, "update-ref", "refs/remotes/origin/old-feat", remote_only)

        # Create destination B'
        self.git(repo, "checkout", "-b", "dest", a)
        b_prime = self.commit_file(repo, "b.txt", "B'\n", "B'")

        # With only a remote-tracking descendant, evolve should be a no-op
        code, stdout, stderr = self.run_cli(repo, "dest", "--source", b)
        self.assertEqual(code, 0, msg=stderr)
        self.assertIn("No local descendant commits", stdout)
        self.assertEqual(self.git(repo, "rev-parse", "refs/remotes/origin/old-feat"), remote_only)

        # Now add a local branch descending from B and evolve using --source B while on dest
        self.git(repo, "checkout", "-b", "local-feat", b)
        self.commit_file(repo, "local.txt", "L\n", "Local feat")
        self.git(repo, "checkout", "dest")

        code2, _, stderr2 = self.run_cli(repo, "dest", "--source", b)
        self.assertEqual(code2, 0, msg=stderr2)
        self.assertEqual(
            self.git(repo, "rev-parse", "local-feat^"),
            b_prime,
        )
        # Remote ref still untouched
        self.assertEqual(self.git(repo, "rev-parse", "refs/remotes/origin/old-feat"), remote_only)

    def test_conflict_manual_git_cherry_pick_skip(self) -> None:
        repo = self.create_repo()
        a = self.commit_file(repo, "shared.txt", "base\n", "A")
        b = self.commit_file(repo, "b.txt", "B\n", "B")
        c = self.commit_file(repo, "shared.txt", "from C\n", "C")
        self.git(repo, "branch", "branch-c", c)
        self.commit_file(repo, "d.txt", "D\n", "D")
        self.git(repo, "branch", "branch-d", "HEAD")

        self.git(repo, "checkout", "-b", "dest", a)
        b_prime = self.commit_file(repo, "shared.txt", "from B'\n", "B'")

        self.git(repo, "checkout", "--detach", b)
        code, _, _ = self.run_cli(repo, "dest")
        self.assertEqual(code, 1)

        # User skips the conflicting cherry-pick directly via git
        self.git(repo, "cherry-pick", "--skip")

        code2, _, stderr2 = self.run_cli(repo, "--continue")
        self.assertEqual(code2, 0, msg=stderr2)
        self.assertEqual(self.git(repo, "rev-parse", "branch-c"), b_prime)
        d_new = self.git(repo, "rev-parse", "branch-d")
        self.assertEqual(self.git(repo, "rev-parse", f"{d_new}^"), b_prime)

    def test_originally_empty_commit_collapses(self) -> None:
        repo = self.create_repo()
        a = self.commit_file(repo, "a.txt", "A\n", "A")
        b = self.commit_file(repo, "b.txt", "B\n", "B")
        self.git(repo, "commit", "--allow-empty", "-m", "Empty C")
        c = self.git(repo, "rev-parse", "HEAD")
        self.git(repo, "branch", "branch-c", c)
        self.commit_file(repo, "d.txt", "D\n", "D")
        self.git(repo, "branch", "branch-d", "HEAD")

        self.git(repo, "checkout", "-b", "dest", a)
        b_prime = self.commit_file(repo, "b.txt", "B'\n", "B'")

        self.git(repo, "checkout", "--detach", b)
        code, stdout, stderr = self.run_cli(repo, "dest")
        self.assertEqual(code, 0, msg=stderr)
        self.assertIn("collapsed", stdout.lower())
        self.assertEqual(self.git(repo, "rev-parse", "branch-c"), b_prime)
        self.assertEqual(self.git(repo, "rev-parse", "branch-d^"), b_prime)

    def test_unrelated_merge_commit_does_not_block_evolve(self) -> None:
        repo = self.create_repo()
        a = self.commit_file(repo, "a.txt", "A\n", "A")

        # Unrelated branch off A with a merge commit (not descending from B)
        self.git(repo, "checkout", "-b", "side1", a)
        self.commit_file(repo, "s1.txt", "s1\n", "Side 1")
        self.git(repo, "checkout", "-b", "side2", a)
        self.commit_file(repo, "s2.txt", "s2\n", "Side 2")
        self.git(repo, "merge", "--no-ff", "side1", "-m", "Unrelated merge")
        unrelated_merge = self.git(repo, "rev-parse", "HEAD")

        # Main chain A -> B -> C and A -> B'
        self.git(repo, "checkout", "main")
        b = self.commit_file(repo, "b.txt", "B\n", "B")
        self.git(repo, "checkout", "-b", "branch-c", b)
        self.commit_file(repo, "c.txt", "C\n", "C")
        self.git(repo, "checkout", "-b", "dest", a)
        b_prime = self.commit_file(repo, "b.txt", "B'\n", "B'")

        self.git(repo, "checkout", "--detach", b)
        code, _, stderr = self.run_cli(repo, "dest")
        self.assertEqual(code, 0, msg=stderr)
        self.assertEqual(self.git(repo, "rev-parse", "branch-c^"), b_prime)
        self.assertEqual(self.git(repo, "rev-parse", "side2"), unrelated_merge)

    def test_running_from_subdirectory(self) -> None:
        repo = self.create_repo()
        a = self.commit_file(repo, "sub/dir/a.txt", "A\n", "A")
        b = self.commit_file(repo, "sub/dir/b.txt", "B\n", "B")
        self.git(repo, "checkout", "-b", "branch-c", b)
        self.commit_file(repo, "sub/dir/c.txt", "C\n", "C")
        self.git(repo, "checkout", "-b", "dest", a)
        b_prime = self.commit_file(repo, "sub/dir/b.txt", "B'\n", "B'")

        self.git(repo, "checkout", "--detach", b)
        subdir = repo / "sub" / "dir"
        code, _, stderr = self.run_cli(subdir, "dest")
        self.assertEqual(code, 0, msg=stderr)
        self.assertEqual(self.git(repo, "rev-parse", "branch-c^"), b_prime)

    def test_color_output_flags_and_env(self) -> None:
        repo = self.create_repo()
        a = self.commit_file(repo, "a.txt", "A\n", "A")
        b = self.commit_file(repo, "b.txt", "B\n", "B")
        self.git(repo, "checkout", "-b", "branch-c", b)
        self.commit_file(repo, "c.txt", "C\n", "C")
        self.git(repo, "checkout", "-b", "dest", a)
        self.commit_file(repo, "b.txt", "B'\n", "B'")

        self.git(repo, "checkout", "--detach", b)

        # Default non-TTY StringIO -> no ANSI escapes
        code, out_plain, _ = self.run_cli(repo, "dest", "--dry-run")
        self.assertEqual(code, 0)
        self.assertNotIn("\x1b[", out_plain)

        # --color=always -> emits ANSI escapes for branches & SHAs
        code, out_color, _ = self.run_cli(repo, "dest", "--dry-run", "--color=always")
        self.assertEqual(code, 0)
        self.assertIn("\x1b[1;32mbranch-c\x1b[0m", out_color)
        self.assertIn("\x1b[33m", out_color)

        # FORCE_COLOR=1 enables color in auto mode, NO_COLOR=1 disables it
        old_force = os.environ.get("FORCE_COLOR")
        old_no = os.environ.get("NO_COLOR")
        try:
            os.environ["FORCE_COLOR"] = "1"
            os.environ.pop("NO_COLOR", None)
            code, out_forced, _ = self.run_cli(repo, "dest", "--color=auto")
            self.assertEqual(code, 0)
            self.assertIn("\x1b[1;32mbranch-c\x1b[0m", out_forced)
            self.assertIn("\x1b[1;32mdest\x1b[0m", out_forced)

            os.environ["NO_COLOR"] = "1"
            code, out_nocolor, _ = self.run_cli(repo, "--status")
            self.assertEqual(code, 0)
            self.assertNotIn("\x1b[", out_nocolor)
        finally:
            if old_force is None:
                os.environ.pop("FORCE_COLOR", None)
            else:
                os.environ["FORCE_COLOR"] = old_force
            if old_no is None:
                os.environ.pop("NO_COLOR", None)
            else:
                os.environ["NO_COLOR"] = old_no

    def test_evolve_picks_up_branches_off_merged_pr_intermediate_commits(self) -> None:
        repo = self.create_repo()
        self.commit_file(repo, "a.txt", "A\n", "A")
        b = self.commit_file(repo, "b.txt", "B\n", "B")

        # PR branch off B: B -> P1 -> P2
        self.git(repo, "checkout", "-b", "pr-branch", b)
        p1 = self.commit_file(repo, "p1.txt", "P1\n", "P1")
        p2 = self.commit_file(repo, "p2.txt", "P2\n", "P2")

        # Stacked branches off intermediate commit P1
        self.git(repo, "checkout", "-b", "side-1", p1)
        self.commit_file(repo, "s1.txt", "S1\n", "S1")
        self.commit_file(repo, "s2.txt", "S2\n", "S2")

        self.git(repo, "checkout", "-b", "side-2", p1)
        self.commit_file(repo, "t1.txt", "T1\n", "T1")

        # Merge PR into dest (merge commit M), plus a branch already on M
        self.git(repo, "checkout", "-b", "dest", b)
        self.git(repo, "merge", "--no-ff", "pr-branch", "-m", "Merge PR")
        merge_sha = self.git(repo, "rev-parse", "HEAD")

        self.git(repo, "checkout", "-b", "already-on-dest", merge_sha)
        x = self.commit_file(repo, "x.txt", "X\n", "X")

        # Evolve from old base B onto merge commit dest
        self.git(repo, "checkout", "--detach", b)
        code, stdout, stderr = self.run_cli(repo, "dest")
        self.assertEqual(code, 0, msg=f"stderr={stderr}\nstdout={stdout}")

        # Side branches off P1 should now sit directly on top of M
        s2_new = self.git(repo, "rev-parse", "side-1")
        s1_new = self.git(repo, "rev-parse", f"{s2_new}^")
        t1_new = self.git(repo, "rev-parse", "side-2")
        self.assertEqual(self.git(repo, "rev-parse", f"{s1_new}^"), merge_sha)
        self.assertEqual(self.git(repo, "rev-parse", f"{t1_new}^"), merge_sha)
        self.assertEqual(self.git(repo, "show", f"{s2_new}:p1.txt"), "P1")
        self.assertEqual(self.git(repo, "show", f"{s2_new}:p2.txt"), "P2")
        self.assertEqual(self.git(repo, "show", f"{s2_new}:s2.txt"), "S2")
        self.assertEqual(self.git(repo, "show", f"{t1_new}:p2.txt"), "P2")
        self.assertEqual(self.git(repo, "show", f"{t1_new}:t1.txt"), "T1")

        # Merged PR branch and branches already descending from dest stay untouched
        self.assertEqual(self.git(repo, "rev-parse", "pr-branch"), p2)
        self.assertEqual(self.git(repo, "rev-parse", "already-on-dest"), x)
        self.assertEqual(self.git(repo, "rev-parse", "dest"), merge_sha)

    def test_evolve_walks_through_intermediate_merge_to_dest(self) -> None:
        repo = self.create_repo()
        self.commit_file(repo, "a.txt", "A\n", "A")
        b = self.commit_file(repo, "b.txt", "B\n", "B")

        # First PR merged into M1
        self.git(repo, "checkout", "-b", "pr1", b)
        p1 = self.commit_file(repo, "p1.txt", "P1\n", "P1")
        self.commit_file(repo, "p2.txt", "P2\n", "P2")

        self.git(repo, "checkout", "-b", "dest", b)
        self.git(repo, "merge", "--no-ff", "pr1", "-m", "Merge PR1")
        m1 = self.git(repo, "rev-parse", "HEAD")

        # Second PR merged into M2 (dest)
        self.git(repo, "checkout", "-b", "pr2", m1)
        self.commit_file(repo, "q1.txt", "Q1\n", "Q1")

        self.git(repo, "checkout", "dest")
        self.git(repo, "merge", "--no-ff", "pr2", "-m", "Merge PR2")
        m2 = self.git(repo, "rev-parse", "HEAD")

        # Side branches off P1 (inside PR1) and off M1 (intermediate merge)
        self.git(repo, "checkout", "-b", "off-pr1", p1)
        self.commit_file(repo, "sp1.txt", "SP1\n", "SP1")

        self.git(repo, "checkout", "-b", "off-m1", m1)
        self.commit_file(repo, "sm1.txt", "SM1\n", "SM1")

        self.git(repo, "checkout", "--detach", b)
        code, stdout, stderr = self.run_cli(repo, "dest")
        self.assertEqual(code, 0, msg=f"stderr={stderr}\nstdout={stdout}")

        self.assertEqual(self.git(repo, "rev-parse", "off-pr1^"), m2)
        self.assertEqual(self.git(repo, "rev-parse", "off-m1^"), m2)

    def test_evolve_ignores_branches_off_pre_source_merged_pr(self) -> None:
        repo = self.create_repo()
        a = self.commit_file(repo, "a.txt", "A\n", "A")
        b = self.commit_file(repo, "b.txt", "B\n", "B")

        # Branch started BEFORE source B, then merged into dest
        self.git(repo, "checkout", "-b", "old-pr", a)
        r1 = self.commit_file(repo, "r1.txt", "R1\n", "R1")
        self.commit_file(repo, "r2.txt", "R2\n", "R2")

        self.git(repo, "checkout", "-b", "off-old-pr", r1)
        u = self.commit_file(repo, "u.txt", "U\n", "U")

        self.git(repo, "checkout", "-b", "dest", b)
        self.git(repo, "merge", "--no-ff", "old-pr", "-m", "Merge old PR")

        # Evolving from B onto dest must NOT pick up off-old-pr (never descended from B)
        self.git(repo, "checkout", "--detach", b)
        code, stdout, stderr = self.run_cli(repo, "dest")
        self.assertEqual(code, 0, msg=f"stderr={stderr}\nstdout={stdout}")
        self.assertIn("No local descendant commits", stdout)
        self.assertEqual(self.git(repo, "rev-parse", "off-old-pr"), u)

    def test_merge_commit_on_side_branch_of_merged_pr_still_aborts(self) -> None:
        repo = self.create_repo()
        self.commit_file(repo, "a.txt", "A\n", "A")
        b = self.commit_file(repo, "b.txt", "B\n", "B")

        self.git(repo, "checkout", "-b", "pr-branch", b)
        p1 = self.commit_file(repo, "p1.txt", "P1\n", "P1")
        self.commit_file(repo, "p2.txt", "P2\n", "P2")

        # Side branch off P1 containing an unmerged merge commit
        self.git(repo, "checkout", "-b", "left", p1)
        self.commit_file(repo, "left.txt", "L\n", "Left")
        self.git(repo, "checkout", "-b", "right", p1)
        self.commit_file(repo, "right.txt", "R\n", "Right")
        self.git(repo, "merge", "--no-ff", "left", "-m", "Side merge")
        side_merge = self.git(repo, "rev-parse", "HEAD")

        self.git(repo, "checkout", "-b", "dest", b)
        self.git(repo, "merge", "--no-ff", "pr-branch", "-m", "Merge PR")

        self.git(repo, "checkout", "--detach", b)
        code, _, stderr = self.run_cli(repo, "dest")
        self.assertEqual(code, 1)
        self.assertIn("merge commit", stderr.lower())
        self.assertIn(side_merge[:7], stderr)


if __name__ == "__main__":
    unittest.main()

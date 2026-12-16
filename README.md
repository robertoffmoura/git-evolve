# git-evolve

[![CI](https://github.com/robertoffmoura/git-evolve/actions/workflows/ci.yml/badge.svg)](https://github.com/robertoffmoura/git-evolve/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/git-evolve)](https://pypi.org/project/git-evolve/)
[![Python Versions](https://img.shields.io/pypi/pyversions/git-evolve)](https://pypi.org/project/git-evolve/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](https://github.com/robertoffmoura/git-evolve/blob/main/LICENSE)

Rebase an entire branching tree of descendant commits and all local branches pointing into it onto a new base commit—Git's equivalent of Mercurial's `hg evolve`.

```text
Before:                          After `git evolve B'`:

     B'                               B'---C'---D'
    /                                /      \
---A---B---C---D                 ---A---B    E'---F'---G'
            \                                      \
             E---F---G                              H'
                  \
                   H
```

## Example

Suppose you amended `Add auth middleware` (`e6ed295`) into `feat-auth` (`d7cb970`) while five branches still descend from the old commit:

![Before and after git log --graph when running git evolve feat-auth](https://raw.githubusercontent.com/robertoffmoura/git-evolve/main/docs/example.svg)

## Features

- **Full descendant tree rebasing**: Automatically discovers all local-branch descendants of a commit and replays them onto the destination.
- **Atomic branch updates**: All cherry-picks run on a detached `HEAD`; local branch refs are updated in a single atomic `git update-ref --stdin` transaction only after every commit succeeds.
- **Conflict resolution workflow**: Persists state in `<git-dir>/evolve-state.json` so you can resolve conflicts and run `git evolve --continue` or cancel cleanly with `git evolve --abort`.
- **Automatic empty-commit collapsing**: Commits whose changes are already present in the destination (or resolve to an empty diff) are dropped automatically, with their descendants and branches collapsing onto the parent commit.
- **Loop & safety guards**: Excludes the destination's ancestry to prevent loops, rejects dirty working trees, checks for branches checked out in other worktrees, and aborts upfront if merge commits exist in the descendant subgraph.
- **Dry-run preview**: Inspect the exact commit tree and branches to move with `--dry-run`.

## Installation

Requires **Python 3.10+** with **zero runtime dependencies**.

```bash
pip install git-evolve
```

Or install as an isolated global CLI tool with `pipx` or `uv` (or run one-off with `uvx`):

```bash
pipx install git-evolve
# or:
uv tool install git-evolve
# or run without installing:
uvx git-evolve <new-base>
```

For local development from source:

```bash
pip install -e ".[dev]"
```

Once `git-evolve` is on your `$PATH`, Git automatically lets you invoke it as `git evolve`.

## Usage

```bash
# Check out the old base commit, then evolve its descendants onto the new base
git checkout <old-base>
git evolve <new-base>

# Or specify the source explicitly without checking it out first
git evolve <new-base> --source <old-base>

# Preview what will be replayed and which branches will move
git evolve <new-base> --dry-run

# After resolving a cherry-pick conflict and staging files with `git add`
git evolve --continue

# Abort an in-progress evolve and restore original HEAD (no branches touched)
git evolve --abort

# Check progress of an active evolve session
git evolve --status
```

## Why not `git rebase --update-refs`, `jj`, or `git-branchless`?

- **`git rebase --update-refs`** (Git 2.38+): Updates intermediate branches along a *single linear chain*, but cannot rebase a *branching tree* of descendants (`C → D`, `C → E → F → G`, `F → H`) in one go—you still have to rebase each leaf branch separately.
- **[Jujutsu (`jj`)](https://github.com/jj-vcs/jj)**: Automatically rebases descendants whenever you edit a commit, and is a great choice if you want to adopt a new VCS workflow. `git-evolve` is for when you want to stay in standard `git` with your existing tools and muscle memory.
- **[`git-branchless`](https://github.com/arxanas/git-branchless)**: A full Mercurial-inspired suite (`git move`, `git smartlog`, `git undo`), but it requires initializing hooks and a metadata database in each repo. `git-evolve` is a single-purpose, zero-dependency Python package with zero per-repo setup that operates strictly on standard Git refs.

## Running Tests

```bash
# Using standard library unittest (zero extra dependencies)
PYTHONPATH=src python3 -m unittest discover -s tests -v

# Or with pytest
pytest
```

## Notes

- Only local branches (`refs/heads/*`) descending from `<old-base>` are discovered and updated; tags, remote-tracking refs, stashes, and branches pointing directly to `<old-base>` are left untouched.
- Because evolving rewrites commit history, any moved branch that was already pushed to a remote will need `git push --force-with-lease`.
- Merge commits inside the descendant graph are rejected upfront before any changes are made.

## License

MIT — see [LICENSE](https://github.com/robertoffmoura/git-evolve/blob/main/LICENSE).

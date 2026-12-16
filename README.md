# git-evolve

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

## Features

- **Full descendant tree rebasing**: Automatically discovers all local-branch descendants of a commit and replays them onto the destination.
- **Atomic branch updates**: All cherry-picks run on a detached `HEAD`; local branch refs are updated in a single atomic `git update-ref --stdin` transaction only after every commit succeeds.
- **Conflict resolution workflow**: Persists state in `<git-dir>/evolve-state.json` so you can resolve conflicts and run `git evolve --continue` or cancel cleanly with `git evolve --abort`.
- **Automatic empty-commit collapsing**: Commits whose changes are already present in the destination (or resolve to an empty diff) are dropped automatically, with their descendants and branches collapsing onto the parent commit.
- **Loop & safety guards**: Excludes the destination's ancestry to prevent loops, rejects dirty working trees, checks for branches checked out in other worktrees, and aborts upfront if merge commits exist in the descendant subgraph.
- **Dry-run preview**: Inspect the exact commit tree and branches to move with `--dry-run`.

## Installation

```bash
pip install git-evolve
```

Or install as an isolated global CLI tool with `pipx` or `uv`:

```bash
pipx install git-evolve
# or:
uv tool install git-evolve
```

For local development from source:

```bash
pip install -e .
```

Once `git-evolve` is on your `$PATH`, Git automatically lets you invoke it as `git evolve`.

## Usage

```bash
# Check out the old base commit (B), then evolve its descendants onto B'
git checkout B
git evolve B'

# Or specify the source explicitly without checking it out first
git evolve B' --source B

# Preview what will be replayed and which branches will move
git evolve B' --dry-run

# After resolving a cherry-pick conflict and staging files with `git add`
git evolve --continue

# Abort an in-progress evolve and restore original HEAD (no branches touched)
git evolve --abort

# Check progress of an active evolve session
git evolve --status
```

## Running Tests

```bash
# Using standard library unittest (zero extra dependencies)
PYTHONPATH=src python3 -m unittest discover -s tests -v

# Or with pytest
pytest
```

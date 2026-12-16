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

## Example

Suppose you amended `Add auth middleware` (`e6ed295`) into `feat-auth` (`d7cb970`) while five branches still descend from the old commit:

![Before and after git log --graph when running git evolve feat-auth](https://raw.githubusercontent.com/robertoffmoura/git-evolve/main/docs/example.svg)

<details>
<summary>Plain-text output</summary>

```text
# Before: 5 branches still descend from the old commit (HEAD)
$ git log --graph --oneline --decorate --all
* d7cb970 (feat-auth) Add auth middleware (fix token check)
| * 180ce5a (feat-receipts) Add PDF receipts
| | * 6109c8e (feat-stripe) Add Stripe webhook
| |/
| * a75ab34 (feat-billing) Add invoice API
| * c9a9762 Add billing models
| | * 211d298 (feat-user-tests) Add user tests
| |/
| * 771e444 (feat-users) Add user endpoints
| * e6ed295 (HEAD) Add auth middleware
|/
* 9df5f2d (main) Initial commit

# Evolve all descendants onto the amended feat-auth commit
$ git evolve feat-auth
Evolved 6 commit(s) onto d7cb970 (feat-auth).
Updated branches:
  - feat-billing: a75ab34 -> a0dc326
  - feat-receipts: 180ce5a -> 7afaa18
  - feat-stripe: 6109c8e -> d793b67
  - feat-user-tests: 211d298 -> 4087cfe
  - feat-users: 771e444 -> 2a327cd
Checked out branch 'feat-auth'.

# After: the entire tree and every branch sit cleanly on feat-auth
$ git log --graph --oneline --decorate --all
* 7afaa18 (feat-receipts) Add PDF receipts
| * d793b67 (feat-stripe) Add Stripe webhook
|/
* a0dc326 (feat-billing) Add invoice API
* 6055887 Add billing models
| * 4087cfe (feat-user-tests) Add user tests
|/
* 2a327cd (feat-users) Add user endpoints
* d7cb970 (HEAD -> feat-auth) Add auth middleware (fix token check)
* 9df5f2d (main) Initial commit
```

</details>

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

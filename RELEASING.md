# Releasing `git-evolve`

Releases are automated via [.github/workflows/publish.yml](.github/workflows/publish.yml) using PyPI Trusted Publishing (OIDC). Pushing a `vX.Y.Z` tag on `main` automatically runs tests, builds the sdist & wheel, publishes to PyPI, and creates a GitHub Release with attached distributions.

## One-Time PyPI Trusted Publishing Setup

Configure GitHub as a Trusted Publisher at `https://pypi.org/manage/project/git-evolve/settings/publishing/`:

- **Owner:** `robertoffmoura`
- **Repository name:** `git-evolve`
- **Workflow name:** `publish.yml`
- **Environment name:** `pypi`

## Cutting a Release

1. Make sure you are on an up-to-date, clean `main` branch:
   ```bash
   git checkout main
   git pull
   ```

2. Bump the version to `X.Y.Z` in both files:
   - `pyproject.toml` (`version = "X.Y.Z"`)
   - `src/git_evolve/__init__.py` (`__version__ = "X.Y.Z"`)

3. Run the test suite locally:
   ```bash
   pytest -v
   ```

4. Commit the version bump:
   ```bash
   git add pyproject.toml src/git_evolve/__init__.py
   git commit -m "Release vX.Y.Z"
   ```

5. Tag the commit and push both `main` and the tag:
   ```bash
   git tag vX.Y.Z
   git push origin main vX.Y.Z
   ```

   > Pushing `main` alongside the tag ensures the workflow's `origin/main` ancestor check passes.

## What Happens Next

The **Release & Publish to PyPI** workflow runs three sequential jobs:

1. **`build`**: Verifies that `vX.Y.Z` is on `origin/main` and matches `pyproject.toml` and `git_evolve.__version__`, runs `pytest -v`, builds the wheel & sdist, and validates metadata with `twine check`.
2. **`publish-pypi`**: Uploads the wheel & sdist to PyPI via OIDC Trusted Publishing.
3. **`github-release`**: Creates the GitHub Release for `vX.Y.Z` with auto-generated release notes and attaches the `.whl` and `.tar.gz` artifacts.

## Manual Fallback

If you ever need to publish manually from your machine:

```bash
rm -rf dist/
uv build
UV_PUBLISH_TOKEN=pypi-<your-token> uv publish
```

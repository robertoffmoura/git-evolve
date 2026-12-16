"""git-evolve: Rebase a DAG of descendant commits and local branches onto a new base."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("git-evolve")
except PackageNotFoundError:  # Running directly from an uninstalled source tree
    __version__ = "0.0.0+dev"

__all__ = ["__version__"]

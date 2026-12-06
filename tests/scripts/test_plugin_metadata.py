"""Validate external submodule registration without initializing or executing them."""

from __future__ import annotations

import configparser
import subprocess
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]

# Submodules live only in these top-level categories: Chrome-extension
# collectors (plugins/) and the external phone-automation tool (uiautomator2/).
SUBMODULE_ROOTS = frozenset({"plugins", "uiautomator2"})


def _submodule_paths() -> set[str]:
    config = configparser.ConfigParser(interpolation=None)
    config.read(ROOT / ".gitmodules", encoding="utf-8")
    paths: set[str] = set()
    for section in config.sections():
        assert section.startswith('submodule "') and section.endswith('"')
        path = config[section]["path"]
        parts = PurePosixPath(path).parts
        assert len(parts) == 2 and parts[0] in SUBMODULE_ROOTS and parts[1] not in {".", ".."}
        assert path == "/".join(parts) and "\\" not in path
        assert path not in paths
        paths.add(path)
        url = config[section]["url"]
        assert url.strip(), f"missing submodule URL: {path}"
    return paths


def _gitlinks(root: str) -> set[str]:
    tree = subprocess.check_output(
        ["git", "ls-tree", "-r", "-z", "HEAD", "--", root], cwd=ROOT,
    )
    return {
        entry.split(b"\t", 1)[1].decode()
        for entry in tree.split(b"\0") if entry.startswith(b"160000 commit ")
    }


def test_plugin_metadata_matches_committed_gitlinks() -> None:
    paths = _submodule_paths()
    gitlinks = set().union(*(_gitlinks(root) for root in sorted(SUBMODULE_ROOTS)))
    assert paths and paths == gitlinks

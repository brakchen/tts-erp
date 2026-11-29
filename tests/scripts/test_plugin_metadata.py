"""Validate collector registration without initializing or executing submodules."""

from __future__ import annotations

import configparser
import subprocess
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]


def test_plugin_metadata_matches_committed_gitlinks() -> None:
    config = configparser.ConfigParser(interpolation=None)
    config.read(ROOT / ".gitmodules", encoding="utf-8")
    paths: set[str] = set()
    for section in config.sections():
        assert section.startswith('submodule "') and section.endswith('"')
        path = config[section]["path"]
        parts = PurePosixPath(path).parts
        assert len(parts) == 2 and parts[0] == "plugins" and parts[1] not in {".", ".."}
        assert path == "/".join(parts) and "\\" not in path
        assert path not in paths
        paths.add(path)
        url = config[section]["url"]
        assert url.strip(), f"missing collector URL: {path}"

    tree = subprocess.check_output(
        ["git", "ls-tree", "-r", "-z", "HEAD", "--", "plugins"], cwd=ROOT,
    )
    gitlinks = {
        entry.split(b"\t", 1)[1].decode()
        for entry in tree.split(b"\0") if entry.startswith(b"160000 commit ")
    }
    assert paths and paths == gitlinks

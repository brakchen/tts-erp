from __future__ import annotations

import hashlib
import importlib
import sqlite3
from pathlib import Path

import pytest

from .conftest import feature_module, make_snapshot, normalized, write_source


def test_snapshot_uses_committed_sqlite_high_water(tmp_path) -> None:
    vectors = normalized([[1, 0], [0, 1], [1, 1]])
    source = tmp_path / "source"
    write_source(source, vectors, dataset_id="TEST_snapshot_high_water")
    db = sqlite3.connect(source / "index.sqlite3")
    db.execute("DELETE FROM videos WHERE video_pk=2")
    db.commit()
    db.close()
    destination = tmp_path / "snapshot"
    snapshot = feature_module("tts_erp_v2.video_search.snapshot")
    manifest = snapshot.create_snapshot(source, destination, dataset_id="TEST_snapshot_high_water")

    assert manifest.row_count == 2
    assert manifest.high_water == 1
    assert manifest.dimension == 768
    assert manifest.dtype == "<f4"
    np = importlib.import_module("numpy")
    saved = np.memmap(destination / "video_sq.npy", mode="r", dtype="<f4", offset=128, shape=(2, 768))
    np.testing.assert_array_equal(saved, vectors[:2])
    assert hashlib.sha256((destination / "video_sq.npy").read_bytes()).hexdigest() == manifest.matrix_sha256
    backup = sqlite3.connect(destination / "index.sqlite3")
    assert backup.execute("SELECT count(*), max(video_pk) FROM videos").fetchone() == (2, 1)
    backup.close()


def test_snapshot_accepts_relative_paths(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    vectors = normalized([[1, 0]])
    write_source(tmp_path / "source", vectors, dataset_id="TEST_snapshot_relative")
    snapshot = feature_module("tts_erp_v2.video_search.snapshot")
    manifest = snapshot.create_snapshot(
        Path("source"),
        Path("snapshot"),
        dataset_id="TEST_snapshot_relative",
    )
    assert manifest.row_count == 1


def test_snapshot_rejects_non_contiguous_source_rows(tmp_path) -> None:
    with pytest.raises(ValueError, match="continuous"):
        make_snapshot(
            tmp_path,
            normalized([[1, 0], [0, 1]]),
            dataset_id="TEST_snapshot_gap",
            video_pks=[0, 2],
        )


@pytest.mark.parametrize("bad", ["nan", "norm"])
def test_snapshot_rejects_invalid_vectors(tmp_path, bad: str) -> None:
    np = importlib.import_module("numpy")
    vectors = normalized([[1, 0], [0, 1]])
    if bad == "nan":
        vectors[1, 0] = np.nan
    else:
        vectors[1] *= 2
    with pytest.raises(ValueError, match="finite|norm"):
        make_snapshot(tmp_path, vectors, dataset_id=f"TEST_snapshot_{bad}")

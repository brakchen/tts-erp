from __future__ import annotations

import hashlib
import importlib
import sqlite3
from pathlib import Path

import pytest


def feature_module(name: str):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        pytest.fail(f"missing video-search feature: {exc}")


def write_source(
    root: Path,
    vectors,
    *,
    dataset_id: str = "TEST_snapshot",
    author_by_row: dict[int, str] | None = None,
    hash_by_row: dict[int, str] | None = None,
    video_pks: list[int] | None = None,
) -> None:
    np = importlib.import_module("numpy")
    root.mkdir(parents=True)
    values = np.asarray(vectors, dtype="<f4")
    pks = video_pks or list(range(len(values)))
    db = sqlite3.connect(root / "index.sqlite3")
    db.execute(
        """CREATE TABLE videos(
        video_pk INTEGER PRIMARY KEY, aweme_id TEXT NOT NULL UNIQUE,
        author_name TEXT NOT NULL, sha256 TEXT NOT NULL,
        size_bytes INTEGER NOT NULL, original_path TEXT NOT NULL,
        local_path TEXT NOT NULL, source TEXT NOT NULL,
        completed_at TEXT NOT NULL, status TEXT NOT NULL CHECK(status='done'))"""
    )
    for i, pk in enumerate(pks):
        sha = hash_by_row or {}
        authors = author_by_row or {}
        db.execute(
            "INSERT INTO videos VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                pk,
                str(100000 + pk),
                authors.get(pk, "TEST_author"),
                sha.get(pk, hashlib.sha256(f"{dataset_id}-{pk}".encode()).hexdigest()),
                1000 + pk,
                f"D:/TEST/{pk}.mp4",
                f"D:/TEST/{hashlib.sha256(str(pk).encode()).hexdigest()}.mp4",
                "TEST_source",
                "2026-12-29 15:50:46",
                "done",
            ),
        )
    db.commit()
    db.close()
    header = b"\x93NUMPY\x01\x00\x76\x00" + (
        "{'descr': '<f4', 'fortran_order': False, 'shape': (%d, 768), }" % len(values)
    ).encode()
    header += b" " * (127 - len(header)) + b"\n"
    assert len(header) == 128
    (root / "emb").mkdir()
    (root / "emb" / "video_sq.npy").write_bytes(header + values.tobytes())


def make_snapshot(
    tmp_path: Path,
    vectors,
    *,
    dataset_id: str,
    author_by_row: dict[int, str] | None = None,
    hash_by_row: dict[int, str] | None = None,
    video_pks: list[int] | None = None,
):
    source = tmp_path / "source"
    write_source(
        source,
        vectors,
        dataset_id=dataset_id,
        author_by_row=author_by_row,
        hash_by_row=hash_by_row,
        video_pks=video_pks,
    )
    snapshot = feature_module("tts_erp_v2.video_search.snapshot")
    destination = tmp_path / "snapshot"
    manifest = snapshot.create_snapshot(source, destination, dataset_id=dataset_id)
    return destination, manifest


def normalized(rows: list[list[float]]):
    np = importlib.import_module("numpy")
    values = np.zeros((len(rows), 768), dtype="<f4")
    values[:, : len(rows[0])] = np.asarray(rows, dtype="<f4")
    values /= np.linalg.norm(values, axis=1, keepdims=True)
    return values

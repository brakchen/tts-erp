from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Self

import numpy as np

from . import DIMENSION, DTYPE, FRAME_FRACTIONS, MODEL, NPY_HEADER_BYTES, RANKER_VERSION
from .manifest import SnapshotManifest, read_manifest

_SHA256 = re.compile(r"[0-9a-f]{64}")
_ROW_COLUMNS = (
    "video_pk,aweme_id,author_name,sha256,size_bytes,original_path,"
    "local_path,source,completed_at,status"
)


def _file_sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _readonly(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=60)
    db.execute("PRAGMA query_only=ON")
    return db


def _validate_row(row: tuple, expected_pk: int) -> None:
    pk, aweme_id, author, sha256, size, original, local, source, completed, status = row
    if (
        pk != expected_pk
        or not str(aweme_id).isdigit()
        or not author
        or not _SHA256.fullmatch(sha256 or "")
        or size <= 0
        or not original
        or not local
        or not source
        or not completed
        or status != "done"
    ):
        raise ValueError(f"invalid source row or non-continuous video_pk at {expected_pk}")


def _validate_vectors(vectors: np.ndarray) -> None:
    if vectors.dtype != np.dtype(DTYPE) or vectors.shape[1:] != (DIMENSION,):
        raise ValueError("invalid vector dtype or dimension")
    if not np.isfinite(vectors).all():
        raise ValueError("vectors must be finite")
    norms = np.linalg.norm(vectors, axis=1)
    if not np.allclose(norms, 1.0, rtol=0, atol=1e-3):
        raise ValueError("invalid vector norm")


def _npy_header(row_count: int) -> bytes:
    output = io.BytesIO()
    np.lib.format.write_array_header_1_0(
        output,
        {"descr": DTYPE, "fortran_order": False, "shape": (row_count, DIMENSION)},
    )
    header = output.getvalue()
    if len(header) != NPY_HEADER_BYTES:
        raise ValueError("unexpected NPY header length")
    return header


def _source_config(source: Path) -> None:
    path = source / "config.json"
    if not path.exists():
        return
    config = json.loads(path.read_text(encoding="utf-8"))
    expected = {
        "channel": "sq",
        "kind": "pooled",
        "dimension": DIMENSION,
        "dtype": DTYPE,
        "model": MODEL,
        "ranker": RANKER_VERSION,
    }
    if any(config.get(key) != value for key, value in expected.items()):
        raise ValueError("source config does not match sq_v1 pooled vectors")
    if tuple(float(value) for value in config.get("frame_fractions", ())) != FRAME_FRACTIONS:
        raise ValueError("source frame fractions differ from sq_v1")


def create_snapshot(
    source: Path, destination: Path, *, dataset_id: str = "sq_v1"
) -> SnapshotManifest:
    source = Path(source)
    destination = Path(destination)
    _source_config(source)
    destination.mkdir(parents=True, exist_ok=False)
    try:
        source_db = _readonly(source / "index.sqlite3")
        try:
            backup = sqlite3.connect(destination / "index.sqlite3")
            try:
                source_db.backup(backup)
            finally:
                backup.close()
        finally:
            source_db.close()

        db = _readonly(destination / "index.sqlite3")
        try:
            row_count, high_water = db.execute(
                "SELECT count(*),coalesce(max(video_pk)+1,0) FROM videos"
            ).fetchone()
            if row_count != high_water:
                raise ValueError("source video_pk values must be continuous")
            for expected, row in enumerate(
                db.execute(f"SELECT {_ROW_COLUMNS} FROM videos ORDER BY video_pk")
            ):
                _validate_row(row, expected)
        finally:
            db.close()

        matrix_path = source / "emb" / "video_sq.npy"
        required = NPY_HEADER_BYTES + row_count * DIMENSION * 4
        if matrix_path.stat().st_size < required:
            raise ValueError("committed vector bytes are shorter than the SQLite index")
        matrix = np.memmap(
            matrix_path,
            mode="r",
            dtype=DTYPE,
            offset=NPY_HEADER_BYTES,
            shape=(row_count, DIMENSION),
        )
        matrix_hash = hashlib.sha256()
        with (destination / "video_sq.npy").open("wb") as output:
            header = _npy_header(row_count)
            output.write(header)
            matrix_hash.update(header)
            for start in range(0, row_count, 1024):
                vectors = np.asarray(matrix[start : start + 1024])
                _validate_vectors(vectors)
                raw = vectors.tobytes()
                output.write(raw)
                matrix_hash.update(raw)
        index_hash = _file_sha256(destination / "index.sqlite3")
        manifest = SnapshotManifest.create(
            dataset_id,
            row_count,
            matrix_hash.hexdigest(),
            index_hash,
        )
        (destination / "manifest.json").write_text(
            json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return manifest
    except BaseException:
        shutil.rmtree(destination)
        raise


class SnapshotReader:
    def __init__(self, snapshot: Path):
        self.snapshot = Path(snapshot)
        self.manifest = read_manifest(self.snapshot)
        for name, expected in (
            ("index.sqlite3", self.manifest.index_sha256),
            ("video_sq.npy", self.manifest.matrix_sha256),
        ):
            actual = _file_sha256(self.snapshot / name)
            if actual != expected:
                raise ValueError(f"snapshot hash mismatch: {name}")
        self.db = _readonly(self.snapshot / "index.sqlite3")
        self.matrix = np.memmap(
            self.snapshot / "video_sq.npy",
            mode="r",
            dtype=DTYPE,
            offset=NPY_HEADER_BYTES,
            shape=(self.manifest.row_count, DIMENSION),
        )

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    def batches(self, batch_size: int) -> Iterator[tuple[list[tuple], np.ndarray]]:
        for start in range(0, self.manifest.row_count, batch_size):
            stop = min(start + batch_size, self.manifest.row_count)
            rows = self.db.execute(
                f"SELECT {_ROW_COLUMNS} FROM videos WHERE video_pk>=? AND video_pk<? "
                "ORDER BY video_pk",
                (start, stop),
            ).fetchall()
            if len(rows) != stop - start:
                raise ValueError("snapshot rows are not continuous")
            for expected, row in enumerate(rows, start):
                _validate_row(row, expected)
            vectors = np.asarray(self.matrix[start:stop])
            _validate_vectors(vectors)
            yield rows, vectors

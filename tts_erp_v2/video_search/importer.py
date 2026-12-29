from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from pgvector import Vector
from pgvector.psycopg import register_vector

from .snapshot import SnapshotReader


@dataclass(frozen=True)
class ImportStats:
    planned: int
    inserted: int
    verified: int


def _plain_url(url: str) -> str:
    if url.startswith("postgresql+psycopg://"):
        return "postgresql://" + url[len("postgresql+psycopg://") :]
    return url


def _register_dataset(conn: psycopg.Connection, reader: SnapshotReader) -> None:
    manifest = reader.manifest
    conn.execute(
        """INSERT INTO video_search.datasets
        (id,model,dimension,dtype,frame_fractions,ranker_version)
        VALUES (%s,%s,%s,%s,%s::jsonb,%s)
        ON CONFLICT (id) DO NOTHING""",
        (
            manifest.dataset_id,
            manifest.model,
            manifest.dimension,
            manifest.dtype,
            json.dumps(manifest.frame_fractions),
            manifest.ranker_version,
        ),
    )
    existing = conn.execute(
        "SELECT model,dimension,dtype,frame_fractions,ranker_version "
        "FROM video_search.datasets WHERE id=%s",
        (manifest.dataset_id,),
    ).fetchone()
    expected = (
        manifest.model,
        manifest.dimension,
        manifest.dtype,
        list(manifest.frame_fractions),
        manifest.ranker_version,
    )
    if existing != expected:
        raise ValueError(f"dataset conflict: {manifest.dataset_id}")


def import_snapshot(
    snapshot: Path,
    db_url: str,
    *,
    batch_size: int = 512,
    confirm: bool = False,
) -> ImportStats:
    if not 1 <= batch_size <= 4096:
        raise ValueError("batch_size must be between 1 and 4096")
    inserted = 0
    verified = 0
    with SnapshotReader(Path(snapshot)) as reader:
        planned = reader.manifest.row_count
        for _rows, _vectors in reader.batches(batch_size):
            pass
        with psycopg.connect(_plain_url(db_url)) as conn:
            conn.autocommit = True
            register_vector(conn)
            conn.execute(
                "SELECT extversion FROM pg_extension WHERE extname='vector'"
            ).fetchone()
            if not confirm:
                return ImportStats(planned=planned, inserted=0, verified=0)
            with conn.transaction():
                _register_dataset(conn, reader)
            for rows, vectors in reader.batches(batch_size):
                now = datetime.now(UTC)
                with conn.transaction():
                    conn.execute("DROP TABLE IF EXISTS pg_temp.video_search_stage")
                    conn.execute(
                        "CREATE TEMP TABLE video_search_stage "
                        "(LIKE video_search.videos INCLUDING DEFAULTS) ON COMMIT DROP"
                    )
                    with conn.cursor().copy(
                        """COPY video_search_stage (
                            dataset_id,video_pk,aweme_id,author_name,sha256,size_bytes,
                            original_path,local_path,source,source_completed_at,
                            embedding,imported_at,created_at,updated_at
                        ) FROM STDIN WITH (FORMAT BINARY)"""
                    ) as copy:
                        copy.set_types(
                            [
                                "text",
                                "bigint",
                                "text",
                                "text",
                                "text",
                                "bigint",
                                "text",
                                "text",
                                "text",
                                "text",
                                "vector",
                                "timestamptz",
                                "timestamptz",
                                "timestamptz",
                            ]
                        )
                        for row, vector in zip(rows, vectors, strict=True):
                            (
                                video_pk,
                                aweme_id,
                                author,
                                sha256,
                                size,
                                original,
                                local,
                                source,
                                completed,
                                _status,
                            ) = row
                            copy.write_row(
                                [
                                    reader.manifest.dataset_id,
                                    video_pk,
                                    aweme_id,
                                    author,
                                    sha256,
                                    size,
                                    original,
                                    local,
                                    source,
                                    completed,
                                    Vector(vector),
                                    now,
                                    now,
                                    now,
                                ]
                            )
                    result = conn.execute(
                        """INSERT INTO video_search.videos
                        (dataset_id,video_pk,aweme_id,author_name,sha256,size_bytes,
                        original_path,local_path,source,source_completed_at,
                        embedding,imported_at,created_at,updated_at)
                        SELECT dataset_id,video_pk,aweme_id,author_name,sha256,size_bytes,
                        original_path,local_path,source,source_completed_at,
                        embedding,imported_at,created_at,updated_at
                        FROM video_search_stage ON CONFLICT DO NOTHING"""
                    )
                    inserted += result.rowcount
                    pks = [row[0] for row in rows]
                    stored = conn.execute(
                        """SELECT dataset_id,video_pk,aweme_id,author_name,sha256,
                        size_bytes,original_path,local_path,source,source_completed_at,
                        embedding FROM video_search.videos
                        WHERE dataset_id=%s AND video_pk=ANY(%s) ORDER BY video_pk""",
                        (reader.manifest.dataset_id, pks),
                    ).fetchall()
                    if len(stored) != len(rows):
                        raise ValueError("video_search conflict: missing inserted row")
                    for row, vector, actual in zip(rows, vectors, stored, strict=True):
                        expected = (
                            reader.manifest.dataset_id,
                            *row[:9],
                        )
                        if actual[:10] != expected or not isinstance(actual[10], Vector):
                            raise ValueError(f"video_search conflict at video_pk={row[0]}")
                        if actual[10].to_numpy().astype("<f4").tobytes() != vector.tobytes():
                            raise ValueError(f"video_search conflict at video_pk={row[0]}")
                    verified += len(rows) - result.rowcount
                    conn.execute("DROP TABLE pg_temp.video_search_stage")
    return ImportStats(planned=planned, inserted=inserted, verified=verified)


def snapshot_status(snapshot: Path, db_url: str) -> dict[str, int]:
    with SnapshotReader(Path(snapshot)) as reader:
        for _rows, _vectors in reader.batches(1024):
            pass
        source_authors, source_hashes = reader.db.execute(
            "SELECT count(DISTINCT author_name),count(DISTINCT sha256) FROM videos"
        ).fetchone()
        with psycopg.connect(_plain_url(db_url)) as conn:
            target = conn.execute(
                """SELECT count(*),coalesce(max(video_pk),-1),
                count(DISTINCT author_name),count(DISTINCT sha256)
                FROM video_search.videos WHERE dataset_id=%s""",
                (reader.manifest.dataset_id,),
            ).fetchone()
        return {
            "sourceRows": reader.manifest.row_count,
            "sourceHighWater": reader.manifest.high_water,
            "sourceAuthors": source_authors,
            "sourceHashes": source_hashes,
            "targetRows": target[0],
            "targetHighWater": target[1],
            "targetAuthors": target[2],
            "targetHashes": target[3],
        }

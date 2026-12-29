from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import psycopg
from pgvector.psycopg import register_vector


@dataclass(frozen=True)
class VideoCandidate:
    aweme_id: str
    video_pk: int
    author_name: str
    sha256: str
    similarity: float
    embedding: np.ndarray


def _plain_url(url: str) -> str:
    if url.startswith("postgresql+psycopg://"):
        return "postgresql://" + url[len("postgresql+psycopg://") :]
    return url


def base_candidates(
    db_url: str,
    *,
    dataset_id: str,
    aweme_id: str,
    through_pk: int | None = None,
    limit: int = 100,
) -> list[VideoCandidate]:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    high_water = (2**63 - 1) if through_pk is None else through_pk
    with psycopg.connect(_plain_url(db_url)) as conn:
        register_vector(conn)
        seed = conn.execute(
            """SELECT video_pk,author_name,sha256 FROM video_search.videos
            WHERE dataset_id=%s AND aweme_id=%s""",
            (dataset_id, aweme_id),
        ).fetchone()
        if seed is None or seed[0] > high_water:
            raise ValueError("seed is outside the requested snapshot")
        rows = conn.execute(
            """WITH candidates AS MATERIALIZED (
                SELECT v.aweme_id,v.video_pk,v.author_name,v.sha256,v.embedding,
                    -(v.embedding <#> seed.embedding) AS similarity,
                    row_number() OVER (
                        PARTITION BY v.sha256
                        ORDER BY v.embedding <#> seed.embedding,v.video_pk
                    ) AS hash_rank
                FROM video_search.videos AS v
                JOIN (
                    SELECT embedding,video_pk,author_name,sha256
                    FROM video_search.videos
                    WHERE dataset_id=%s AND aweme_id=%s
                ) AS seed ON true
                WHERE v.dataset_id=%s AND v.author_name=seed.author_name
                    AND v.video_pk<=%s AND v.sha256<>seed.sha256
            )
            SELECT aweme_id,video_pk,author_name,sha256,embedding,similarity
            FROM candidates WHERE hash_rank=1
            ORDER BY similarity DESC,video_pk ASC LIMIT %s""",
            (dataset_id, aweme_id, dataset_id, high_water, limit),
        ).fetchall()
    return [
        VideoCandidate(
            aweme_id=row[0],
            video_pk=row[1],
            author_name=row[2],
            sha256=row[3],
            embedding=row[4].to_numpy(),
            similarity=float(row[5]),
        )
        for row in rows
    ]

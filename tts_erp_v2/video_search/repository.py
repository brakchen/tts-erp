from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import numpy as np
from pgvector.psycopg import register_vector
from sqlalchemy.pool import PoolProxiedConnection

from tts_erp_v2.db.base import get_engine

from .ranker_v1.ranker import Ranker
from .ranker_v1.subset import near_subset

_SHA256 = re.compile(r"[0-9a-f]{64}")


class SeedNotFoundError(ValueError):
    pass


class SnapshotConflictError(ValueError):
    pass


class ConfirmationError(ValueError):
    pass


@dataclass(frozen=True)
class VideoCandidate:
    aweme_id: str
    video_pk: int
    author_name: str
    sha256: str
    similarity: float
    embedding: np.ndarray


@dataclass(frozen=True)
class SearchItem:
    rank: int
    aweme_id: str
    video_pk: int
    similarity: float
    confirmed_allowed: bool
    replaced_by_feedback: bool


@dataclass(frozen=True)
class SearchResult:
    dataset_id: str
    author: str
    through_pk: int
    total_works: int
    distinct_files: int
    candidate_count: int
    near_threshold: float | None
    ranker_version: str
    ranking: str
    confirmed_count: int
    items: list[SearchItem]


@dataclass(frozen=True)
class _AuthorBank:
    author_name: str
    ids: np.ndarray
    aweme_ids: list[str]
    hashes: np.ndarray
    vectors: np.ndarray
    seed_index: int
    distinct_files: int


def _sqlalchemy_url(url: str) -> str:
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


@contextmanager
def _connection(db_url: str, *, vector: bool = False) -> Iterator[PoolProxiedConnection]:
    with get_engine(_sqlalchemy_url(db_url)).raw_connection() as conn:
        if vector:
            register_vector(conn.driver_connection)
        yield conn


def _load_bank(conn, dataset_id: str, aweme_id: str, through_pk: int | None) -> _AuthorBank:
    high_water = (2**63 - 1) if through_pk is None else through_pk
    seed = conn.execute(
        "SELECT video_pk,author_name FROM video_search.videos WHERE dataset_id=%s AND aweme_id=%s",
        (dataset_id, aweme_id),
    ).fetchone()
    if seed is None:
        raise SeedNotFoundError(aweme_id)
    if seed[0] > high_water:
        raise SnapshotConflictError(aweme_id)
    ids: list[int] = []
    aweme_ids: list[str] = []
    hashes: list[str] = []
    vectors: list[np.ndarray] = []
    seed_index = -1
    driver = conn.driver_connection
    driver.execute("BEGIN")
    try:
        driver.execute(
            """DECLARE video_search_author_bank CURSOR FOR
            SELECT video_pk,aweme_id,sha256,embedding FROM video_search.videos
            WHERE dataset_id=%s AND author_name=%s AND video_pk<=%s ORDER BY video_pk""",
            (dataset_id, seed[1], high_water),
        )
        while True:
            rows = driver.execute("FETCH FORWARD 1000 FROM video_search_author_bank").fetchall()
            if not rows:
                break
            for row in rows:
                if not _SHA256.fullmatch(row[2] or ""):
                    raise SnapshotConflictError(aweme_id)
                ids.append(int(row[0]))
                aweme_ids.append(str(row[1]))
                if row[1] == aweme_id:
                    seed_index = len(ids) - 1
                hashes.append(row[2])
                vectors.append(row[3].to_numpy())
    finally:
        driver.execute("ROLLBACK")
    if seed_index < 0:
        raise SnapshotConflictError(aweme_id)
    hash_array = np.asarray(hashes, dtype="S64")
    return _AuthorBank(
        author_name=seed[1],
        ids=np.asarray(ids, dtype=np.int64),
        aweme_ids=aweme_ids,
        hashes=hash_array,
        vectors=np.asarray(vectors, dtype=np.float32),
        seed_index=seed_index,
        distinct_files=len(np.unique(hash_array)),
    )


def _rank(bank: _AuthorBank, confirmed: list[str], near: bool) -> tuple[list[int], list[int], _AuthorBank]:
    if near:
        selected = near_subset(bank.vectors, bank.hashes, bank.seed_index)
        bank = _AuthorBank(
            author_name=bank.author_name,
            ids=bank.ids[selected],
            aweme_ids=[bank.aweme_ids[index] for index in selected],
            hashes=bank.hashes[selected],
            vectors=bank.vectors[selected],
            seed_index=int(np.searchsorted(selected, bank.seed_index)),
            distinct_files=len(np.unique(bank.hashes)),
        )
    if bank.distinct_files < 101:
        if confirmed:
            raise ConfirmationError("small-pool")
        scores = bank.vectors @ bank.vectors[bank.seed_index]
        seen = {bank.hashes[bank.seed_index]}
        result = []
        for index in np.argsort(-scores, kind="stable"):
            if bank.hashes[index] not in seen:
                seen.add(bank.hashes[index])
                result.append(int(index))
        return result, result, bank
    ranker = Ranker(bank.vectors, bank.hashes)
    positions = {aweme_id: index for index, aweme_id in enumerate(bank.aweme_ids)}
    try:
        picks = [positions[aweme_id] for aweme_id in confirmed]
    except KeyError as exc:
        raise ConfirmationError(str(exc.args[0])) from None
    base = ranker.main([bank.seed_index], 100)
    if any(index not in base[:20] for index in picks):
        raise ConfirmationError("head-20")
    result = ranker.rank(bank.seed_index, picks)
    return base, result, bank


def rank_candidates(
    db_url: str,
    *,
    dataset_id: str,
    aweme_id: str,
    through_pk: int | None = None,
    near: bool = False,
    confirmed: list[str] | None = None,
) -> SearchResult:
    chosen = list(dict.fromkeys(confirmed or []))
    with _connection(db_url, vector=True) as conn:
        bank = _load_bank(conn, dataset_id, aweme_id, through_pk)
    base, result, ranked = _rank(bank, chosen, near)
    base_ids = {ranked.aweme_ids[index] for index in base}
    return SearchResult(
        dataset_id=dataset_id,
        author=bank.author_name,
        through_pk=int(bank.ids[-1]),
        total_works=len(bank.ids),
        distinct_files=bank.distinct_files,
        candidate_count=len(np.unique(ranked.hashes)) - 1,
        near_threshold=0.99 if near else None,
        ranker_version="1.0.0",
        ranking="frozen" if ranked.distinct_files >= 101 else "base-small-pool",
        confirmed_count=len(chosen),
        items=[
            SearchItem(
                rank=position,
                aweme_id=ranked.aweme_ids[index],
                video_pk=int(ranked.ids[index]),
                similarity=float(ranked.vectors[ranked.seed_index] @ ranked.vectors[index]),
                confirmed_allowed=ranked.distinct_files >= 101 and position <= 20,
                replaced_by_feedback=ranked.aweme_ids[index] not in base_ids,
            )
            for position, index in enumerate(result, 1)
        ],
    )


@dataclass(frozen=True)
class VectorCandidate:
    aweme_id: str
    video_pk: int
    author_name: str
    similarity: float


@dataclass(frozen=True)
class VectorSearchResult:
    through_pk: int
    total_works: int
    distinct_files: int
    items: list[VectorCandidate]


def video_drive_file_id(db_url: str, *, dataset_id: str, aweme_id: str) -> str | None:
    with _connection(db_url) as conn:
        row = conn.execute(
            "SELECT drive_file_id FROM video_search.videos WHERE dataset_id=%s AND aweme_id=%s",
            (dataset_id, aweme_id),
        ).fetchone()
    if row is None:
        raise SeedNotFoundError(aweme_id)
    return row[0]


def vector_candidates(
    db_url: str,
    *,
    dataset_id: str,
    embedding: list[float] | np.ndarray,
    limit: int = 100,
) -> VectorSearchResult:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    vector = np.asarray(embedding, dtype=np.float32)
    if (
        vector.shape != (768,)
        or not np.isfinite(vector).all()
        or abs(float(np.linalg.norm(vector)) - 1.0) > 0.001
    ):
        raise ValueError("invalid query vector")
    with _connection(db_url, vector=True) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        stats = conn.execute(
            """SELECT count(*),count(DISTINCT sha256),max(video_pk)
            FROM video_search.videos WHERE dataset_id=%s""",
            (dataset_id,),
        ).fetchone()
        if stats is None or stats[0] == 0:
            raise SeedNotFoundError(dataset_id)
        items = []
        seen = set()
        total = int(stats[0])
        scanned = 0
        fetch_size = min(total, max(1000, limit * 10))
        after = None
        while True:
            query = """SELECT aweme_id,video_pk,author_name,sha256,
                embedding <#> %s::vector AS distance
                FROM video_search.videos WHERE dataset_id=%s AND video_pk<=%s"""
            parameters = [vector, dataset_id, stats[2]]
            if after is not None:
                query += """ AND (
                    (embedding <#> %s::vector) > %s
                    OR ((embedding <#> %s::vector) = %s AND video_pk > %s)
                )"""
                parameters.extend([vector, after[0], vector, after[0], after[1]])
            query += " ORDER BY embedding <#> %s::vector,video_pk ASC LIMIT %s"
            parameters.extend([vector, fetch_size])
            rows = conn.execute(query, tuple(parameters)).fetchall()
            scanned += len(rows)
            for row in rows:
                if row[3] in seen:
                    continue
                seen.add(row[3])
                items.append(
                    VectorCandidate(
                        aweme_id=row[0],
                        video_pk=int(row[1]),
                        author_name=row[2],
                        similarity=float(-row[4]),
                    )
                )
                if len(items) == limit:
                    break
            if len(items) == limit or len(rows) < fetch_size or scanned >= total:
                break
            after = (float(rows[-1][4]), int(rows[-1][1]))
            fetch_size = min(total - scanned, fetch_size * 4)
    return VectorSearchResult(
        through_pk=int(stats[2]),
        total_works=int(stats[0]),
        distinct_files=int(stats[1]),
        items=items,
    )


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
    with _connection(db_url, vector=True) as conn:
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

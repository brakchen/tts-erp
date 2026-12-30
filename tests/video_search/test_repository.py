from __future__ import annotations

import hashlib
import importlib
from contextlib import contextmanager

from sqlalchemy import event

from .conftest import feature_module, make_snapshot, normalized


def test_base_candidates_match_snapshot_scope_dedup_and_stable_order(
    tmp_path, db_url: str
) -> None:
    dataset = "TEST_query_base"
    shared_hash = hashlib.sha256(b"TEST_shared").hexdigest()
    vectors = normalized(
        [
            [1, 0],
            [1, 0],
            [0.6, 0.8],
            [0.6, 0.8],
            [0, 1],
            [1, 0],
            [0.6, 0.8],
        ]
    )
    destination, _ = make_snapshot(
        tmp_path,
        vectors,
        dataset_id=dataset,
        author_by_row={6: "TEST_other_author"},
        hash_by_row={0: shared_hash, 1: shared_hash},
    )
    importer = feature_module("tts_erp_v2.video_search.importer")
    importer.import_snapshot(destination, db_url, confirm=True)
    repository = feature_module("tts_erp_v2.video_search.repository")

    result = repository.base_candidates(
        db_url, dataset_id=dataset, aweme_id="100000", limit=100
    )
    assert [row.aweme_id for row in result] == ["100005", "100002", "100003", "100004"]
    assert [row.video_pk for row in result[1:3]] == [2, 3]
    assert result[1].similarity == result[2].similarity
    assert all(row.author_name == "TEST_author" for row in result)

    earlier = repository.base_candidates(
        db_url,
        dataset_id=dataset,
        aweme_id="100000",
        through_pk=3,
        limit=100,
    )
    assert [row.aweme_id for row in earlier] == ["100002", "100003"]


def test_base_candidates_rejects_seed_outside_snapshot(tmp_path, db_url: str) -> None:
    dataset = "TEST_query_missing_seed"
    destination, _ = make_snapshot(
        tmp_path, normalized([[1, 0], [0, 1]]), dataset_id=dataset
    )
    importer = feature_module("tts_erp_v2.video_search.importer")
    importer.import_snapshot(destination, db_url, confirm=True)
    repository = feature_module("tts_erp_v2.video_search.repository")

    import pytest

    with pytest.raises(ValueError, match="snapshot"):
        repository.base_candidates(
            db_url,
            dataset_id=dataset,
            aweme_id="100001",
            through_pk=0,
            limit=100,
        )


def test_repository_reuses_and_returns_a_pooled_connection(tmp_path, db_url: str, db_engine) -> None:
    dataset = "TEST_query_connection_pool"
    destination, _ = make_snapshot(
        tmp_path, normalized([[1, 0], [0, 1]]), dataset_id=dataset
    )
    importer = feature_module("tts_erp_v2.video_search.importer")
    importer.import_snapshot(destination, db_url, confirm=True)
    repository = feature_module("tts_erp_v2.video_search.repository")
    backend_pids = []
    physical_pids = []

    def record_backend(dbapi_connection, _record, _proxy):
        backend_pids.append(dbapi_connection.info.backend_pid)

    def record_connect(dbapi_connection, _record):
        physical_pids.append(dbapi_connection.info.backend_pid)

    event.listen(db_engine, "checkout", record_backend)
    event.listen(db_engine, "connect", record_connect)
    try:
        repository.video_drive_file_id(db_url, dataset_id=dataset, aweme_id="100000")
        repository.video_drive_file_id(db_url, dataset_id=dataset, aweme_id="100001")
    finally:
        event.remove(db_engine, "checkout", record_backend)
        event.remove(db_engine, "connect", record_connect)

    assert len(backend_pids) == 2
    assert len(physical_pids) <= 1
    assert db_engine.pool.checkedout() == 0


def test_vector_candidates_reads_each_candidate_row_once(
    tmp_path, db_url: str, db_engine, monkeypatch
) -> None:
    dataset = "TEST_query_keyset_pages"
    np = importlib.import_module("numpy")
    rng = np.random.default_rng(7625)
    vectors = rng.normal(size=(1100, 768)).astype(np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    destination, _ = make_snapshot(
        tmp_path,
        vectors,
        dataset_id=dataset,
        hash_by_row={index: "a" * 64 for index in range(1000)},
    )
    importer = feature_module("tts_erp_v2.video_search.importer")
    importer.import_snapshot(destination, db_url, confirm=True)
    repository = feature_module("tts_erp_v2.video_search.repository")
    pooled_connection = repository._connection
    row_counts = []

    @contextmanager
    def recording_connection(url, *, vector=False):
        with pooled_connection(url, vector=vector) as conn:
            class RecordingConnection:
                def __getattr__(self, name):
                    return getattr(conn, name)

                def execute(self, statement, parameters=None):
                    cursor = conn.execute(statement, parameters)
                    if "ORDER BY embedding <#>" in statement:
                        row_counts.append(cursor.rowcount)
                    return cursor

            yield RecordingConnection()

    monkeypatch.setattr(repository, "_connection", recording_connection)
    result = repository.vector_candidates(db_url, dataset_id=dataset, embedding=vectors[0])

    assert len(result.items) == 100
    assert len({item.aweme_id for item in result.items}) == 100
    assert result.items[0].aweme_id == "100000"
    assert row_counts == [1000, 100]


def test_load_bank_uses_a_server_side_cursor(tmp_path, db_url: str, db_engine) -> None:
    dataset = "TEST_query_streaming_bank"
    destination, _ = make_snapshot(
        tmp_path, normalized([[1, 0], [0, 1], [1, 1]]), dataset_id=dataset
    )
    importer = feature_module("tts_erp_v2.video_search.importer")
    importer.import_snapshot(destination, db_url, confirm=True)
    repository = feature_module("tts_erp_v2.video_search.repository")
    declarations = []

    with repository._connection(db_url, vector=True) as conn:
        class RecordingConnection:
            def __getattr__(self, name):
                if name == "driver_connection":
                    return self
                return getattr(conn, name)

            def __setattr__(self, name, value):
                setattr(conn, name, value)

            def execute(self, statement, parameters=None):
                if statement.startswith("DECLARE video_search_author_bank"):
                    declarations.append(statement)
                return conn.execute(statement, parameters)

        bank = repository._load_bank(RecordingConnection(), dataset, "100001", None)

    assert len(declarations) == 1
    assert bank.seed_index == 1
    assert bank.ids.tolist() == [0, 1, 2]
    assert bank.vectors.shape == (3, 768)
    assert bank.distinct_files == 3

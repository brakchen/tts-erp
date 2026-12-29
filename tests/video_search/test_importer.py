from __future__ import annotations

import importlib

import pytest

from scripts._db_url import normalize_db_url

from .conftest import feature_module, make_snapshot, normalized


def _target_count(db_url: str, dataset_id: str) -> int:
    psycopg = importlib.import_module("psycopg")
    with psycopg.connect(normalize_db_url(db_url)) as conn:
        return conn.execute(
            "SELECT count(*) FROM video_search.videos WHERE dataset_id=%s", (dataset_id,)
        ).fetchone()[0]


def test_binary_import_roundtrip_and_replay(tmp_path, db_url: str) -> None:
    dataset = "TEST_import_roundtrip"
    destination, _ = make_snapshot(
        tmp_path, normalized([[1, 0], [0, 1], [1, 1]]), dataset_id=dataset
    )
    importer = feature_module("tts_erp_v2.video_search.importer")
    stats = importer.import_snapshot(destination, db_url, batch_size=2, confirm=True)
    assert (stats.inserted, stats.verified, stats.planned) == (3, 0, 3)
    replay = importer.import_snapshot(destination, db_url, batch_size=2, confirm=True)
    assert (replay.inserted, replay.verified, replay.planned) == (0, 3, 3)

    psycopg = importlib.import_module("psycopg")
    pgvector = importlib.import_module("pgvector.psycopg")
    np = importlib.import_module("numpy")
    with psycopg.connect(normalize_db_url(db_url)) as conn:
        pgvector.register_vector(conn)
        rows = conn.execute(
            "SELECT video_pk,embedding,imported_at FROM video_search.videos "
            "WHERE dataset_id=%s ORDER BY video_pk",
            (dataset,),
        ).fetchall()
    assert len(rows) == 3
    expected = normalized([[1, 0], [0, 1], [1, 1]])
    for row, vector in zip(rows, expected, strict=True):
        np.testing.assert_array_equal(row[1].to_numpy().tobytes(), vector.tobytes())
        assert row[2].tzinfo is not None


def test_dry_run_validates_without_writing(tmp_path, db_url: str) -> None:
    dataset = "TEST_import_dry_run"
    destination, _ = make_snapshot(
        tmp_path, normalized([[1, 0]]), dataset_id=dataset
    )
    importer = feature_module("tts_erp_v2.video_search.importer")
    stats = importer.import_snapshot(destination, db_url, confirm=False)
    assert stats.planned == 1
    assert _target_count(db_url, dataset) == 0


def test_status_and_cli_dry_run(tmp_path, db_url: str, capsys) -> None:
    dataset = "TEST_import_status"
    source = tmp_path / "source"
    from .conftest import write_source

    write_source(source, normalized([[1, 0], [0, 1]]), dataset_id=dataset)
    cli = feature_module("tts_erp_v2.video_search.__main__")
    destination = tmp_path / "snapshot"
    assert cli.main(
        ["snapshot", "--source", str(source), "--destination", str(destination),
         "--dataset-id", dataset]
    ) == 0
    assert cli.main(["import", "--snapshot", str(destination), "--db-url", db_url]) == 0
    payload = capsys.readouterr().out
    assert '"planned": 2' in payload
    importer = feature_module("tts_erp_v2.video_search.importer")
    status = importer.snapshot_status(destination, db_url)
    assert status["sourceRows"] == 2
    assert status["targetRows"] == 0
    assert status["sourceHighWater"] == 1
    assert status["targetHighWater"] == -1


def test_each_batch_commits_before_the_next_batch(
    tmp_path, db_url: str, monkeypatch
) -> None:
    dataset = "TEST_import_batch_commit"
    destination, _ = make_snapshot(
        tmp_path, normalized([[1, 0], [0, 1], [1, 1]]), dataset_id=dataset
    )
    importer = feature_module("tts_erp_v2.video_search.importer")
    original = importer.SnapshotReader.batches
    calls = 0

    def checked_batches(self, size):
        nonlocal calls
        for rows, vectors in original(self, size):
            calls += 1
            if calls == 6:
                assert _target_count(db_url, dataset) == 2
            yield rows, vectors

    monkeypatch.setattr(importer.SnapshotReader, "batches", checked_batches)
    stats = importer.import_snapshot(destination, db_url, batch_size=2, confirm=True)
    assert stats.inserted == 3


def test_import_rejects_same_key_with_different_vector(tmp_path, db_url: str) -> None:
    dataset = "TEST_import_conflict"
    destination, _ = make_snapshot(tmp_path, normalized([[1, 0]]), dataset_id=dataset)
    importer = feature_module("tts_erp_v2.video_search.importer")
    importer.import_snapshot(destination, db_url, confirm=True)

    other = tmp_path / "other"
    other.mkdir()
    from .conftest import write_source

    write_source(other / "source", normalized([[0, 1]]), dataset_id=dataset)
    snapshot = feature_module("tts_erp_v2.video_search.snapshot")
    snapshot.create_snapshot(other / "source", other / "snapshot", dataset_id=dataset)
    with pytest.raises(ValueError, match="conflict"):
        importer.import_snapshot(other / "snapshot", db_url, confirm=True)
    assert _target_count(db_url, dataset) == 1

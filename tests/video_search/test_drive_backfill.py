from __future__ import annotations

import importlib

import psycopg
import pytest

from tests.video_search.conftest import make_snapshot, normalized


class _Response:
    status_code = 200

    def __init__(self, text):
        self.content = text.encode()


class _Session:
    summary_id = "summary"

    def _rows(self, file_id):
        if file_id == "summary":
            return [{"博主": "TEST_author", "明细索引文件ID": "detail-file-1"}]
        if file_id == "detail-file-1":
            return [
                {"作品ID": "100000", "Drive文件ID": "drive-file-1"},
                {"作品ID": "100001", "Drive文件ID": "existing-file-1"},
                {"作品ID": "100002", "Drive文件ID": "drive-file-2"},
                {"作品ID": "100003", "Drive文件ID": "drive-file-3"},
            ]
        raise AssertionError(file_id)

    def get(self, url, **kwargs):
        if url.endswith("/summary"):
            return _Response("博主,明细索引文件ID\nTEST_author,detail-file-1\n")
        if url.endswith("/detail-file-1"):
            return _Response(
                "作品ID,Drive文件ID\n100000,drive-file-1\n100001,existing-file-1\n100002,drive-file-2\n100003,drive-file-3\n"
            )
        raise AssertionError(url)


def _import_rows(tmp_path, db_url, dataset):
    destination, _ = make_snapshot(
        tmp_path,
        normalized([[1, 2, 3], [4, 5, 6], [7, 8, 9]]),
        dataset_id=dataset,
    )
    importer = importlib.import_module("tts_erp_v2.video_search.importer")
    importer.import_snapshot(destination, db_url, confirm=True)


def _stored(db_url, dataset):
    with psycopg.connect(db_url.replace("postgresql+psycopg://", "postgresql://", 1)) as conn:
        return conn.execute(
            "SELECT aweme_id,drive_file_id FROM video_search.videos WHERE dataset_id=%s ORDER BY aweme_id",
            (dataset,),
        ).fetchall()


def test_backfill_is_dry_run_idempotent_and_reads_mapping_directly(tmp_path, db_url: str) -> None:
    dataset = "TEST_drive_backfill"
    _import_rows(tmp_path, db_url, dataset)
    with psycopg.connect(db_url.replace("postgresql+psycopg://", "postgresql://", 1)) as conn:
        conn.execute(
            "UPDATE video_search.videos SET drive_file_id=%s WHERE dataset_id=%s AND aweme_id=%s",
            ("existing-file-1", dataset, "100001"),
        )
        column = conn.execute(
            """SELECT data_type,is_nullable FROM information_schema.columns
            WHERE table_schema='video_search' AND table_name='videos' AND column_name='drive_file_id'"""
        ).fetchone()
    assert column == ("text", "YES")
    module = importlib.import_module("tts_erp_v2.video_search.drive_backfill")

    preview = module.backfill_drive_links(db_url, dataset_id=dataset, session=_Session())
    assert preview == {"planned": 3, "updated": 0, "verified": 1, "conflicts": 0}
    assert _stored(db_url, dataset) == [("100000", None), ("100001", "existing-file-1"), ("100002", None)]

    result = module.backfill_drive_links(db_url, dataset_id=dataset, session=_Session(), confirm=True)
    assert result == {"planned": 3, "updated": 2, "verified": 1, "conflicts": 0}
    assert _stored(db_url, dataset) == [
        ("100000", "drive-file-1"), ("100001", "existing-file-1"), ("100002", "drive-file-2"),
    ]
    repeated = module.backfill_drive_links(db_url, dataset_id=dataset, session=_Session(), confirm=True)
    assert repeated == {"planned": 3, "updated": 0, "verified": 3, "conflicts": 0}

    repository = importlib.import_module("tts_erp_v2.video_search.repository")
    assert repository.video_drive_reference(db_url, dataset_id=dataset, aweme_id="100002") == (
        "TEST_author", "drive-file-2"
    )


def test_backfill_refuses_to_overwrite_a_different_existing_file_id(tmp_path, db_url: str) -> None:
    dataset = "TEST_drive_backfill_conflict"
    _import_rows(tmp_path, db_url, dataset)
    with psycopg.connect(db_url.replace("postgresql+psycopg://", "postgresql://", 1)) as conn:
        conn.execute(
            "UPDATE video_search.videos SET drive_file_id=%s WHERE dataset_id=%s AND aweme_id=%s",
            ("different-file-1", dataset, "100001"),
        )
    module = importlib.import_module("tts_erp_v2.video_search.drive_backfill")

    with pytest.raises(module.DriveConflictError):
        module.backfill_drive_links(db_url, dataset_id=dataset, session=_Session(), confirm=True)
    assert _stored(db_url, dataset) == [("100000", None), ("100001", "different-file-1"), ("100002", None)]


def test_backfill_rejects_two_file_ids_for_one_aweme(db_url: str) -> None:
    module = importlib.import_module("tts_erp_v2.video_search.drive_backfill")

    class DuplicateSession(_Session):
        def _rows(self, file_id):
            rows = super()._rows(file_id)
            if file_id == "detail-file-1":
                return [*rows, {"作品ID": "100000", "Drive文件ID": "other-file-1"}]
            return rows

    with pytest.raises(module.DriveConflictError):
        module.backfill_drive_links(db_url, dataset_id="TEST_drive_backfill", session=DuplicateSession())

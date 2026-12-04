"""Sync-worker job and CLI for raw cold-archive uploads.

The scheduled entrypoint only uploads objects and writes pointers. Payload
purge is a separate CLI command, default-off, and requires explicit
confirmation. This job is intended to run on the API/Worker host, not on
the Postgres host.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence

from sqlalchemy.orm import Session

from tts_erp_v2.jobs.runner import run_job
from tts_erp_v2.storage.raw_archive import (
    ARCHIVE_TABLES,
    DEFAULT_BATCH_SIZE,
    PURGE_ALLOW_ENV,
    PURGE_ALLOW_VALUE,
    PURGE_CONFIRM_PHRASE,
    MinioRawArchiveStore,
    PurgeNotConfirmedError,
    SqlArchiveRepository,
    archive_tables,
    assert_purge_confirmed,
    clamp_batch_size,
    clamp_max_rows,
    purge_tables,
)

log = logging.getLogger("tts_erp_v2.jobs.raw_cold_archive")

JOB_NAME = "raw.cold_archive"


def run(
    session: Session,
    *,
    store: MinioRawArchiveStore | None = None,
    repo: SqlArchiveRepository | None = None,
    tables: Sequence[str] | None = None,
    batch_size: int | None = None,
    max_rows: int | None = None,
    max_payload_bytes: int | None = None,
) -> dict[str, int]:
    """Upload pending raw rows and write cold pointers. Never purges."""
    if store is None:
        store = MinioRawArchiveStore.from_env()
    return archive_tables(
        session,
        store=store,
        repo=repo,
        tables=tables,
        batch_size=batch_size,
        max_rows=max_rows,
        max_payload_bytes=max_payload_bytes,
    )


def run_scheduled(session: Session) -> dict[str, int]:
    """Scheduler entrypoint: upload + pointer only, never purge."""
    with run_job(session, job_name=JOB_NAME) as job:
        result = run(session)
        job.rows_total = result["rows_total"]
        job.rows_inserted = result["rows_inserted"]
        job.rows_failed = result["rows_failed"]
        if job.rows_failed:
            job.status = "failed"
    return result


def _parse_tables(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    names = [part.strip() for part in raw.split(",") if part.strip()]
    unknown = [name for name in names if name not in ARCHIVE_TABLES]
    if unknown:
        raise SystemExit(f"unknown table(s): {', '.join(unknown)}")
    return names


def _session():
    from tts_erp_v2.db.base import get_session_factory

    return get_session_factory()()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Upload raw payloads to the private tts-erp-raw-archive bucket "
            "or (separately, default off) purge already-archived hot payloads."
        )
    )
    sub = parser.add_subparsers(dest="command", required=True)

    upload = sub.add_parser("upload", help="Upload payloads and write pointers")
    upload.add_argument("--table", help="Comma-separated table keys (default: all five)")
    upload.add_argument("--batch-size", type=int, default=None)
    upload.add_argument("--max-rows", type=int, default=None)
    upload.add_argument("--max-payload-bytes", type=int, default=None)

    purge = sub.add_parser(
        "purge",
        help=(
            "NULL hot payloads after pointer + checksum + heat-window checks. "
            "Disabled unless confirmation flags, "
            f"{PURGE_ALLOW_ENV}={PURGE_ALLOW_VALUE}, and "
            "ALLOW_PROD_DESTRUCTIVE=1 (prod-shape) are all present."
        ),
    )
    purge.add_argument("--table", help="Comma-separated table keys (default: all five)")
    purge.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    purge.add_argument("--max-rows", type=int, default=None)
    purge.add_argument(
        "--confirm-purge-payloads",
        action="store_true",
        help="Required explicit confirmation that hot payloads may be nulled",
    )
    purge.add_argument(
        "--confirm-phrase",
        default="",
        help=f"Must be exactly {PURGE_CONFIRM_PHRASE}",
    )

    args = parser.parse_args(argv)
    tables = _parse_tables(getattr(args, "table", None))
    batch_size = clamp_batch_size(args.batch_size)
    max_rows = clamp_max_rows(args.max_rows) if args.max_rows is not None else None

    session = _session()
    try:
        if args.command == "upload":
            result = run(
                session,
                tables=tables,
                batch_size=batch_size,
                max_rows=max_rows,
                max_payload_bytes=args.max_payload_bytes,
            )
            print(
                "uploaded={rows_inserted} failed={rows_failed} scanned={rows_total}".format(
                    **result
                )
            )
            return 0 if result["rows_failed"] == 0 else 1
        try:
            assert_purge_confirmed(
                confirm=args.confirm_purge_payloads,
                confirm_phrase=args.confirm_phrase,
            )
        except PurgeNotConfirmedError as error:
            print(str(error), file=sys.stderr)
            return 2
        from tts_erp_v2.api.deps import require_destructive_script_guard

        require_destructive_script_guard(
            script_name="raw_cold_archive_purge",
            confirmation=True,
            dangerous=True,
        )
        try:
            result = purge_tables(
                session,
                store=MinioRawArchiveStore.from_env(),
                tables=tables,
                batch_size=batch_size,
                max_rows=max_rows,
                confirm=args.confirm_purge_payloads,
                confirm_phrase=args.confirm_phrase,
            )
        except PurgeNotConfirmedError as error:
            print(str(error), file=sys.stderr)
            return 2
        print(
            "purged={rows_inserted} skipped={rows_failed} scanned={rows_total}".format(
                **result
            )
        )
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())

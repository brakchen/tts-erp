from __future__ import annotations

import argparse
import json
import os
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from .drive_backfill import backfill_drive_links
from .importer import import_snapshot, snapshot_status
from .snapshot import create_snapshot


def _database_url(value: str | None) -> str:
    url = value or os.environ.get("TTS_ERP_DB_URL", "")
    if not url:
        raise ValueError("TTS_ERP_DB_URL is required")
    return url


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tts_erp_v2.video_search")
    commands = parser.add_subparsers(dest="command", required=True)

    snapshot = commands.add_parser("snapshot")
    snapshot.add_argument("--source", type=Path, required=True)
    snapshot.add_argument("--destination", type=Path, required=True)
    snapshot.add_argument("--dataset-id", default="sq_v1")

    load = commands.add_parser("import")
    load.add_argument("--snapshot", type=Path, required=True)
    load.add_argument("--db-url")
    load.add_argument("--batch-size", type=int, default=512)
    load.add_argument("--confirm", action="store_true")

    status = commands.add_parser("status")
    status.add_argument("--snapshot", type=Path, required=True)
    status.add_argument("--db-url")

    backfill = commands.add_parser("backfill-drive")
    backfill.add_argument("--dataset-id", default="sq_v1")
    backfill.add_argument("--db-url")
    backfill.add_argument("--confirm", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "snapshot":
        payload = create_snapshot(
            args.source, args.destination, dataset_id=args.dataset_id
        ).to_dict()
    elif args.command == "import":
        payload = asdict(
            import_snapshot(
                args.snapshot,
                _database_url(args.db_url),
                batch_size=args.batch_size,
                confirm=args.confirm,
            )
        )
    elif args.command == "backfill-drive":
        payload = backfill_drive_links(
            _database_url(args.db_url), dataset_id=args.dataset_id, confirm=args.confirm
        )
    else:
        payload = snapshot_status(args.snapshot, _database_url(args.db_url))
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

from __future__ import annotations

import re

import psycopg

from .drive_client import DriveClient, DriveConflictError
from .importer import _plain_url

_FILE_ID = re.compile(r"[A-Za-z0-9_-]{10,100}")


def backfill_drive_links(
    db_url: str,
    *,
    dataset_id: str,
    session=None,
    confirm: bool = False,
) -> dict[str, int]:
    client = session or DriveClient()
    summary = client._rows(client.summary_id)
    planned = []
    seen = {}
    for summary_row in summary:
        detail_id = summary_row.get("明细索引文件ID", "")
        if not _FILE_ID.fullmatch(detail_id):
            continue
        for row in client._rows(detail_id):
            aweme_id = row.get("作品ID") or ""
            file_id = row.get("Drive文件ID") or ""
            if not aweme_id.isdigit() or not _FILE_ID.fullmatch(file_id):
                raise DriveConflictError(aweme_id)
            if seen.get(aweme_id, file_id) != file_id:
                raise DriveConflictError(aweme_id)
            if aweme_id not in seen:
                seen[aweme_id] = file_id
                planned.append((aweme_id, file_id))
    with psycopg.connect(_plain_url(db_url)) as conn:
        stored = conn.execute(
            "SELECT aweme_id,drive_file_id FROM video_search.videos WHERE dataset_id=%s AND aweme_id=ANY(%s)",
            (dataset_id, [aweme_id for aweme_id, _ in planned]),
        ).fetchall()
        existing = {row[0]: row[1] for row in stored}
        updates = []
        verified = []
        conflicts = []
        for aweme_id, file_id in planned:
            if aweme_id not in existing:
                continue
            current = existing[aweme_id]
            if current is None:
                updates.append((file_id, aweme_id))
            elif current == file_id:
                verified.append(aweme_id)
            else:
                conflicts.append(aweme_id)
        if conflicts and confirm:
            raise DriveConflictError(",".join(conflicts))
        updated = 0
        if confirm:
            for file_id, aweme_id in updates:
                result = conn.execute(
                    """UPDATE video_search.videos SET drive_file_id=%s
                    WHERE dataset_id=%s AND aweme_id=%s AND drive_file_id IS NULL""",
                    (file_id, dataset_id, aweme_id),
                )
                if result.rowcount != 1:
                    raise DriveConflictError(aweme_id)
                updated += 1
            for aweme_id, file_id in planned:
                if aweme_id not in existing:
                    continue
                current = conn.execute(
                    "SELECT drive_file_id FROM video_search.videos WHERE dataset_id=%s AND aweme_id=%s",
                    (dataset_id, aweme_id),
                ).fetchone()
                if current is None or current[0] != file_id:
                    raise DriveConflictError(aweme_id)
    return {
        "planned": len(updates) + len(verified),
        "updated": updated,
        "verified": len(verified),
        "conflicts": len(conflicts),
    }

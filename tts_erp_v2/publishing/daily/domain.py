"""Pure protocol validation and evidence rules for daily publication."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID


class DailyError(ValueError):
    def __init__(self, code: str, http_status: int = 409):
        self.code = code
        self.http_status = http_status
        super().__init__(code)


OPERATIONS = frozenset({
    "precheck_device", "publish_one", "verify_submission", "scan_link_candidates",
    "link_one", "verify_link", "audit_batch", "closeout_device", "verify_human_resolution",
})
STEPS = {
    "precheck_device": {"observe", "read"},
    "publish_one": {"prepare", "submit", "observe"},
    "verify_submission": {"observe", "read", "verify"},
    "scan_link_candidates": {"read", "observe"},
    "link_one": {"read", "create_once", "verify"},
    "verify_link": {"read", "verify"},
    "audit_batch": {"read", "verify"},
    "closeout_device": {"closeout", "observe"},
    "verify_human_resolution": {"human_resolution", "observe"},
}
WRITE_STEPS = frozenset({"submit", "create_once"})
ACTIVE_ACTIONS = ("leased", "inflight", "orphaned")
LEASE_SECONDS = 45
MAX_RECOVERY_ROUNDS = 3


def canonical_hash(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def require_text(params: dict, key: str, *, max_length: int = 500) -> str:
    value = params.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        raise DailyError(f"INVALID_{key.upper()}", 422)
    return value.strip()


def identifier(value: Any, field: str = "id") -> UUID:
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise DailyError(f"INVALID_{field.upper()}", 422) from exc


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def require_evidence(params: dict) -> list[str]:
    refs = params.get("evidenceRefs")
    if not isinstance(refs, list) or not refs or any(not isinstance(x, str) or not x or len(x) > 1000 for x in refs):
        raise DailyError("EVIDENCE_REQUIRED", 422)
    return refs


def require_identity(facts: dict, snapshot: dict) -> None:
    if facts.get("accountId") != snapshot.get("accountId"):
        raise DailyError("ACCOUNT_IDENTITY_MISMATCH")
    if "deviceSerial" in facts and facts["deviceSerial"] != snapshot.get("deviceSerial"):
        raise DailyError("DEVICE_IDENTITY_MISMATCH")


def published_evidence(facts: dict, snapshot: dict, params: dict) -> str:
    require_evidence(params)
    require_identity(facts, snapshot)
    if facts.get("verdict") != "published":
        raise DailyError("PUBLICATION_NOT_VERIFIED")
    return require_text(facts, "platformVideoId", max_length=200)


def linked_evidence(facts: dict, snapshot: dict, platform_video_id: str | None, params: dict) -> None:
    require_evidence(params)
    require_identity(facts, snapshot)
    if not platform_video_id or facts.get("platformVideoId") != platform_video_id:
        raise DailyError("PLATFORM_VIDEO_MISMATCH")
    if facts.get("scanComplete") is not True or facts.get("linkedProductIds") != [snapshot["productId"]]:
        raise DailyError("PRODUCT_LINK_NOT_VERIFIED")


def validate_step(operation: str, step_id: str, input_hash: str, expected_hash: str) -> None:
    if step_id not in STEPS.get(operation, set()):
        raise DailyError("STEP_NOT_ALLOWED")
    if input_hash != expected_hash:
        raise DailyError("INPUT_SNAPSHOT_MISMATCH")


def match_platform_candidates(rows: list[dict], snapshot: dict, submitted_at: datetime, now: datetime) -> list[dict]:
    """Match a new-plan marker, frozen account mapping and bounded time window.

    Advertising identity_info is deliberately not used as a source-video ID.
    Legacy captions without a publication marker cannot be auto-associated.
    """
    marker = snapshot.get("publicationMarker")
    if not isinstance(marker, str) or not re.fullmatch(r"#tkd[0-9a-f]{32}", marker):
        return []
    matcher = re.compile(r"(?<![\w#])" + re.escape(marker) + r"(?![\w])")
    expected_username = str(snapshot.get("accountName", "")).removeprefix("@").casefold()
    if not expected_username:
        return []
    candidates: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict) or not matcher.search(str(row.get("caption", ""))):
            continue
        if str(row.get("username", "")).removeprefix("@").casefold() != expected_username:
            continue
        if snapshot.get("platformAccountId") and str(row.get("platformAccountId")) != snapshot["platformAccountId"]:
            continue
        raw = row.get("createdAt")
        try:
            if isinstance(raw, (int, float)) and not isinstance(raw, bool) or isinstance(raw, str) and raw.isdigit():
                stamp = float(raw)
                created = datetime.fromtimestamp(stamp / 1000 if stamp > 10**12 else stamp, UTC)
            else:
                created = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if created.tzinfo is None:
                continue
        except (ValueError, TypeError, OverflowError, OSError):
            continue
        if not submitted_at - timedelta(minutes=2) <= created <= min(now + timedelta(minutes=2), submitted_at + timedelta(hours=2)):
            continue
        platform_id = row.get("platformVideoId")
        if isinstance(platform_id, str) and platform_id:
            candidates[platform_id] = row
    return list(candidates.values())

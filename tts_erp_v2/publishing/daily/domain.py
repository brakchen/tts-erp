"""Pure protocol validation and evidence rules for daily publication."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any
from uuid import UUID


class DailyError(ValueError):
    def __init__(self, code: str, http_status: int = 409):
        self.code = code
        self.http_status = http_status
        super().__init__(code)


OPERATIONS = frozenset({
    "publish_device", "precheck_device", "publish_one", "verify_submission",
    "closeout_device", "verify_human_resolution",
})
STEPS = {
    "precheck_device": {"roster", "observe", "read"},
    "publish_one": {"ensure_account", "prepare", "submit", "observe"},
    "verify_submission": {"observe", "read", "verify"},
    "closeout_device": {"closeout", "observe"},
    "verify_human_resolution": {"human_resolution", "observe"},
}
WRITE_STEPS = frozenset({"submit"})
ACTIVE_ACTIONS = ("leased", "orphaned")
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
    """The phone is the identity; the account is whatever that phone is on."""
    if "deviceSerial" in facts and facts["deviceSerial"] != snapshot.get("deviceSerial"):
        raise DailyError("DEVICE_IDENTITY_MISMATCH")


def published_evidence(facts: dict, snapshot: dict, params: dict) -> str:
    require_evidence(params)
    require_identity(facts, snapshot)
    if snapshot.get("executionMode") == "inventory_v2":
        from .allocation import username_key
        try:
            matches = username_key(facts.get("observedAccount")) == username_key(snapshot.get("expectedAccount"))
        except ValueError:
            matches = False
        proof = facts.get("platformProof")
        if not isinstance(proof, dict):
            raise DailyError("PLATFORM_PROOF_REQUIRED")
        attempted, created = proof.get("attemptedAt"), proof.get("createdAt")
        platform = facts.get("platformVideoId")
        if (not matches or not isinstance(platform, str) or not re.fullmatch("[1-9][0-9]{0,19}", platform)
                or type(attempted) is not int or type(created) is not int or not 0 < attempted <= created
                or proof != {"source": "tiktok_display_v1", "deviceSerial": snapshot.get("deviceSerial"),
                             "runId": snapshot.get("runId"), "observedAccount": username_key(snapshot["expectedAccount"]),
                             "publicationMarker": snapshot.get("publicationMarker"), "platformVideoId": platform,
                             "attemptedAt": attempted, "createdAt": created}
                or params["evidenceRefs"] != ["urn:tts-daily:evidence:sha256:" + canonical_hash(proof)]
                or not snapshot.get("runId") or not snapshot.get("deviceSerial")
                or not re.fullmatch("#tkd[0-9a-f]{32}", str(snapshot.get("publicationMarker")))
                or any(facts.get(k) != snapshot[k] for k in ("runId", "deviceSerial", "publicationMarker"))
                or facts.get("uniqueMatch") is not True or facts.get("evidenceRunId") != snapshot["runId"]
                or facts.get("evidenceRefs") != params["evidenceRefs"]
                or facts.get("platformVideoId") in (snapshot["runId"], snapshot["publicationMarker"], snapshot.get("relativePath"))):
            raise DailyError("INVALID_PUBLICATION_EVIDENCE")
    if facts.get("verdict") != "published":
        raise DailyError("PUBLICATION_NOT_VERIFIED")
    return require_text(facts, "platformVideoId", max_length=200)


def validate_step(operation: str, step_id: str, input_hash: str, expected_hash: str) -> None:
    if step_id not in STEPS.get(operation, set()):
        raise DailyError("STEP_NOT_ALLOWED")
    if input_hash != expected_hash:
        raise DailyError("INPUT_SNAPSHOT_MISMATCH")

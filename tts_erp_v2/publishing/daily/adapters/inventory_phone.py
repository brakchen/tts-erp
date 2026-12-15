"""Inventory-only checks performed in the leased phone child."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ..allocation import username_key
from .phone_controls import closeout

REQUIRED = ("roster", "switch_by_username", "expected_identity", "click_receipt", "verify_by_run_id", "display_proof")


def negotiate(api: Any) -> None:
    get = getattr(api, "capabilities", None)
    caps = get() if callable(get) else {}
    if not isinstance(caps, dict) or any(type(caps.get(k)) is not int or caps[k] != 1 for k in REQUIRED):
        raise RuntimeError("PHONE_CAPABILITY_MISSING")


def hardware(adb: Any, serial: str) -> str:
    code, value = adb(serial, ["shell", "getprop", "ro.serialno"])
    if code or not serial or (value or "").strip() != serial:
        raise RuntimeError("DEVICE_SERIAL_MISMATCH")
    return serial


def ensure(phone: Any, adb: Any, serial: str, expected: str) -> dict:
    hardware(adb, serial)
    phone.set_expected_account(expected)
    result = phone.ensure_account(expected)
    if (result.get("serial") != serial or result.get("verified") is not True
            or username_key(result.get("observedAccount")) != username_key(expected)):
        raise RuntimeError("ACCOUNT_IDENTITY_MISMATCH")
    return {"deviceSerial": serial, "observedSerial": serial, "expectedAccount": expected,
            "observedAccount": result["observedAccount"], "accountVerified": True}


def roster(phone: Any, adb: Any, serial: str, originals: dict) -> dict:
    hardware(adb, serial)
    result = {"observedSerial": serial, "deviceSerial": serial, "screenOriginals": originals,
              "deviceReady": False, "noInFlight": False, "reasonCode": "ROSTER_UNAVAILABLE"}
    try:
        observed = phone.list_accounts()
        accounts = observed["accounts"]
        current = observed["currentAccount"]
        if observed["serial"] != serial:
            raise RuntimeError("DEVICE_SERIAL_MISMATCH")
        keys = {username_key(name) for name in accounts}
        if isinstance(accounts, list) and len(accounts) == len(keys) == 3 and username_key(current) in keys:
            result.update(accounts=accounts, currentAccount=current, deviceReady=True, reasonCode=None,
                          sampledAt=datetime.now(UTC).isoformat())
        else:
            result["reasonCode"] = "INVALID_ACCOUNT_ROSTER"
    except (ValueError, KeyError, TypeError):
        result["reasonCode"] = "INVALID_ACCOUNT_ROSTER"
    finally:
        hardware(adb, serial)
        restored = closeout(adb, serial, originals, lambda s, key: adb(s, ["shell", "input", "keyevent", key]))
        result.update(restored)
        if all(restored.get(k) is True for k in ("appClosed", "homeVisible", "screenRestored", "screenOff")):
            result["noInFlight"] = True
        else:
            result.update(deviceReady=False, reasonCode="PRECHECK_RESTORE_FAILED")
    return result


def display_observation(phone: Any, payload: dict) -> dict:
    """Keep platform identity separate from the leased device's idle observation."""
    serial, run = payload["deviceSerial"], payload["runId"]
    proof = phone.verify_by_run_id(run, expected_account=payload["expectedAccount"],
                                   publication_marker=payload["publicationMarker"])
    if proof.get("serial") != serial or proof.get("runId") != run:
        raise RuntimeError("PROOF_IDENTITY_MISMATCH")
    fields = ("runId", "observedAccount", "publicationMarker", "platformVideoId", "uniqueMatch",
              "platformProof", "evidenceRunId", "evidenceRefs", "reasonCode")
    return {"deviceSerial": serial, **{k: proof[k] for k in fields if k in proof},
            "verdict": "published" if proof.get("status") == "verified" else "inconclusive"}

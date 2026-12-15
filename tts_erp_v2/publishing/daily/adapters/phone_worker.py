"""Private per-action child. Only bridge.py may drive its checkpoint protocol."""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import json
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..manifest import contained_file, file_hash
from . import inventory_phone
from .phone_controls import (
    CaptchaStop,
    capture_screenshot,
    closeout,
    human_identity,
    is_auth_challenge_error,
    publication_observation,
    restore_editor,
    screen_settings,
    tree_has_auth_challenge,
    tree_has_logged_out,
    tree_is_idle,
)

# The contract version this child is written against. A phone tree that
# declares anything else is refused before the first step, instead of failing
# at the moment a phone is tapped.
PHONE_API_VERSION = 1

# The wire contract with bridge.py. A bridge that declares anything else is
# refused before this child touches a phone.
PROTOCOL_VERSION = 1

# How often a child that is blocked waiting for a permission proves it is still
# alive, so the bridge can tell a hung child from a dead one.
HEARTBEAT_SECONDS = 30.0


def read_tree(phone: Any) -> tuple[Any, bool]:
    """Read the UI tree and report an authentication challenge.

    Pinned legacy builds raise ``requires_auth`` from the tree read; older
    builds return the tree, so the returned tree is scanned with the same words.
    """
    try:
        tree = phone.tree()
    except Exception as error:
        if is_auth_challenge_error(error):
            return None, True
        raise
    return tree, tree_has_auth_challenge(tree)


def main() -> int:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    wire = sys.stdout
    lock = threading.Lock()
    beating = threading.Event()
    stage = "request"

    def emit(message: dict[str, Any]) -> None:
        with lock:
            wire.write(json.dumps(message, ensure_ascii=False) + "\n")
            wire.flush()

    try:
        request = json.loads(sys.stdin.readline())
        if request.get("protocolVersion") != PROTOCOL_VERSION:
            raise RuntimeError("BRIDGE_PROTOCOL_VERSION_MISMATCH")
        payload, config = request["input"], request["config"]
        operation = request["operation"]

        interval = min(max(float(config.get("heartbeatSeconds", HEARTBEAT_SECONDS)), 0.1), 300.0)
        def beat() -> None:
            while not beating.wait(interval):
                emit({"type": "heartbeat"})
        threading.Thread(target=beat, daemon=True).start()

        def step(name: str, call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
            emit({"type": "step", "stepId": name})
            permission = json.loads(sys.stdin.readline())
            if inventory and name == "submit":
                deadline = permission.pop("deadline", 0)
                inventory_phone.hardware(adb, serial)
                if time.monotonic() >= deadline:
                    raise RuntimeError("STEP_GRANT_EXPIRED")
            if permission != {"allow": True, "stepId": name}:
                raise RuntimeError("STEP_PERMISSION_INVALID")
            try:
                result = call()
            except CaptchaStop:
                result = {**facts, "captchaDetected": True}
            emit({"type": "step_result", "stepId": name, "result": result})
            ack = json.loads(sys.stdin.readline())
            if ack.get("continue") is not True:
                raise RuntimeError("STOP_AT_CHECKPOINT")
            return result

        stage = "phone_api"
        # Fixed module name in the configured phone tree. No API-supplied code.
        root = Path(config["legacyPhoneRoot"]).resolve(strict=True)
        sys.path.insert(0, str(root))
        with contextlib.redirect_stdout(sys.stderr):
            # phone_api is the phone tree's only external entry: it owns the adapter
            # installation, the device profile, the live address of a wireless phone
            # and the two checkpoints. Nothing else in that tree is imported here.
            phone_api = importlib.import_module("phone_api")
            if phone_api.API_VERSION != PHONE_API_VERSION:
                raise RuntimeError("PHONE_API_VERSION_MISMATCH")
            # Legacy music verification uses a finally that dismisses its sheet.
            # Guard this actual cleanup exit in the isolated child, never its source.
            phone_api.configure(
                restore_editor=lambda ui, nodes: restore_editor(ui, tree_has_auth_challenge, nodes))
            inventory = payload.get("executionMode") == "inventory_v2"
            if inventory:
                inventory_phone.negotiate(phone_api)
            serial = payload["deviceSerial"]
            stage = "open_phone"
            phone = phone_api.open_phone(serial)
            adb = phone_api.adb
            facts = {k: payload[k] for k in ("deviceSerial", "productId") if k in payload}
            # The bridge only grants a step after this, so announcing readiness
            # here is what proves the child reached the phone without acting.
            emit({"type": "ready", "protocolVersion": PROTOCOL_VERSION})
            stage = operation

            def idle_observation() -> dict[str, Any]:
                """Prove the phone itself carries no in-flight write.

                This is a question about the device, not about the post: a run that
                was never submitted still leaves the phone idle, and the server must
                not quarantine a device forever because a post could not be found.
                """
                try:
                    tree, captcha = read_tree(phone)
                except Exception as error:  # noqa: BLE001 - any read failure cannot prove idleness
                    return {"noInFlight": False,
                            "idleReason": f"TREE_UNREADABLE:{type(error).__name__}"}
                if captcha:
                    return {"noInFlight": False, "idleReason": "AUTH_CHALLENGE"}
                if not tree_is_idle(tree):
                    return {"noInFlight": False, "idleReason": "SCENE_NOT_SETTLED"}
                return {"noInFlight": True, "idleReason": None}

            def observe() -> dict[str, Any]:
                run_id = payload.get("runId") or facts.get("runId")
                # Read the screen before the legacy verify navigates anywhere.
                idle = idle_observation()
                if not run_id:
                    return {**facts, "verdict": "inconclusive",
                            "reasonCode": "RUN_ID_REQUIRED", **idle}
                try:
                    if inventory:
                        inventory_phone.hardware(adb, serial)
                        proof = inventory_phone.display_observation(phone, payload)
                        return {**facts, **proof, **idle_observation()}
                    code, state = phone.verify(run_id)
                except Exception as error:  # noqa: BLE001 - the legacy phone API raises anything
                    # A missing submission marker, a dead run directory or a legacy
                    # crash all mean the post cannot be judged. The device still can.
                    return {**facts, "runId": run_id, "verdict": "inconclusive",
                            "reasonCode": "VERIFY_UNAVAILABLE",
                            "verifyError": type(error).__name__ if inventory else f"{type(error).__name__}: {error}", **idle}
                observation = publication_observation(state, None, code)
                return {**facts, "runId": run_id, "legacyCode": code, **observation,
                        **idle,
                        "noInFlight": bool(observation["noInFlight"] or idle["noInFlight"])}
            if operation == "publish_one":
                source = Path(config["sources"][payload["sourceId"]])
                video = contained_file(source, payload["relativePath"])
                if file_hash(video) != payload["sha256"]:
                    raise RuntimeError("MATERIAL_HASH_CHANGED")
                remote = "erp_" + hashlib.sha256(payload["publicationKey"].encode()).hexdigest()[:32] + ".mp4"
                if inventory:
                    from ..manifest import CAPTION_FILES
                    caption_path = next((video.parent / name for name in CAPTION_FILES
                                         if (video.parent / name).is_file() and (video.parent / name).stat().st_size), None)
                    if not caption_path or file_hash(contained_file(source, caption_path.relative_to(source).as_posix())) != payload["captionSha256"]:
                        raise RuntimeError("CAPTION_HASH_CHANGED")
                    facts.update(step("ensure_account", lambda: inventory_phone.ensure(
                        phone, adb, serial, payload["expectedAccount"])))
                    if not facts.get("accountVerified"):
                        raise RuntimeError("ACCOUNT_IDENTITY_MISMATCH")
                def prepare() -> dict[str, Any]:
                    _, captcha = read_tree(phone)
                    if captcha:
                        return {**facts, "captchaDetected": True, "noInFlight": True}
                    phone.push_video(video, remote)
                    media = phone.media_id(remote)
                    if not media or not media.get("media_id"):
                        raise RuntimeError("MEDIA_NOT_VISIBLE")
                    code, state = phone.prepare(media["media_id"], payload["caption"])
                    if code != 0 or not state.get("run_id"):
                        _, captcha = read_tree(phone)
                        if captcha:
                            return {**facts, "captchaDetected": True, "noInFlight": True}
                        raise RuntimeError("PREPARE_NOT_CONFIRMED")
                    if inventory:
                        facts["publicationKey"] = payload["publicationKey"]
                    return {**facts, "runId": state["run_id"], "prepared": True}
                facts.update(step("prepare", prepare))
                run_id = facts["runId"]

                # The phone tree records its submission marker BEFORE it clicks
                # publish, so this grant checkpoint is the only place that click runs.
                def before_submit(perform: Callable[[], Any]) -> Any:
                    def once() -> dict[str, Any]:
                        perform()
                        return {**facts, "submissionAttempted": True, "runId": run_id,
                                **({"clickReturned": True} if inventory else {})}
                    return step("submit", once)
                def before_observe(perform: Callable[[], Any]) -> Any:
                    def inspect_published() -> dict[str, Any]:
                        try:
                            return perform()
                        except Exception:
                            _, captcha = read_tree(phone)
                            if captcha:
                                return {**facts, "captchaDetected": True, "noInFlight": False}
                            raise
                    return step("observe", inspect_published)
                code, state = phone.publish(run_id, before_submit=before_submit,
                                            before_observe=before_observe)
                facts.update(submissionAttempted=bool(state.get("submission_attempted_at")), legacyCode=code)
                observation = publication_observation(state, payload.get("expectedAccount") if inventory else None, code)
                if inventory:
                    observation.pop("uiReceipt", None)
                    observation.update(verdict="inconclusive", platformVideoId=None, **idle_observation())
                facts.update(observation)
                # A UI receipt without a platform ID cannot establish exact platform identity.
                result = {"outcome": "submitted" if facts["submissionAttempted"] else "unknown", "facts": facts}
            elif operation == "verify_submission":
                observed = step("observe", observe)
                # This outcome reports UI evidence only. The server keeps identity
                # unresolved without a verified platformVideoId.
                result = {"outcome": "published_verified" if observed["verdict"] == "published" else "unknown", "facts": observed}
                if inventory and observed.get("evidenceRefs"):
                    result["evidenceRefs"] = observed["evidenceRefs"]
            elif operation in {"precheck_device", "verify_human_resolution"}:
                def inspect() -> dict[str, Any]:
                    if inventory:
                        inventory_phone.hardware(adb, serial)
                    tree, captcha = read_tree(phone)
                    if captcha:
                        return {**facts, "captchaDetected": True, "deviceReady": False,
                                "noInFlight": True,
                                "reasonCode": "CAPTCHA_REQUIRES_HUMAN"}
                    if tree is not None and tree_has_logged_out(tree):
                        # A logged-out account blocks the legacy roster navigation
                        # entirely; report it for human re-login instead of crashing.
                        shot_dir = config.get("screenshotDirectory") or Path(config["lockDirectory"]).parent / "screenshots"
                        screenshot = capture_screenshot(adb, serial, shot_dir)
                        return {**facts, "captchaDetected": True, "accountLoggedOut": True,
                                "deviceReady": False, "noInFlight": True,
                                "reasonCode": "ACCOUNT_LOGGED_OUT",
                                **({"screenshotPath": screenshot} if screenshot else {})}
                    if operation == "precheck_device":
                        # The phone is the identity: ready means on screen, awake and
                        # not on a challenge page. Account history is not checked.
                        originals = screen_settings(adb, serial)
                        return {**facts, "deviceReady": True, "screenOriginals": originals, "reasonCode": None}
                    # A hold-resolution check must not navigate, switch, or close a
                    # scene. Only accept the expected username already in this tree.
                    texts = {str(n.get("text", "")).strip().casefold() for n in tree.iter()}
                    identity_input = {**payload, "noInFlight": tree_is_idle(tree)} if inventory else payload
                    return {**facts, "captchaAbsent": True, **human_identity(identity_input, texts)}
                observed = step("human_resolution" if operation == "verify_human_resolution" else "observe", inspect)
                if inventory and operation == "precheck_device" and observed.get("deviceReady"):
                    originals = observed["screenOriginals"]
                    observed = step("roster", lambda: inventory_phone.roster(phone, adb, serial, originals))
                passed = observed.get("deviceReady") if operation == "precheck_device" else observed.get("noInFlight")
                result = {"outcome": ("precheck_passed" if operation == "precheck_device" else "human_verified") if passed else "blocked",
                          "facts": observed, "reasonCode": observed.get("reasonCode")}
            elif operation == "closeout_device":
                def finish_phone() -> dict[str, Any]:
                    _, captcha = read_tree(phone)
                    if captcha:
                        return {**facts, "captchaDetected": True, "noInFlight": True}
                    return {**facts, "noInFlight": True, **closeout(adb, serial, payload.get("screenOriginals"),
                                                lambda s, key: adb(s, ["shell", "input", "keyevent", key]))}
                observed = step("closeout", finish_phone)
                complete = all(observed.get(key) is True for key in ("appClosed", "homeVisible", "screenRestored", "screenOff"))
                result = {"outcome": "closed_out" if complete else "unknown", "facts": observed}
            else:
                raise RuntimeError("OPERATION_UNSUPPORTED")
            emit({"type": "done", "result": result})
        return 0
    except Exception as error:  # noqa: BLE001 - the bridge needs a stage, not a traceback
        # Dying silently leaves the bridge unable to tell "never reached the
        # phone" from "died mid-tap". Name the stage instead.
        emit({"type": "crash", "stage": stage, "errorType": type(error).__name__,
              "error": str(error)[:500]})
        return 1
    finally:
        beating.set()


if __name__ == "__main__":
    raise SystemExit(main())

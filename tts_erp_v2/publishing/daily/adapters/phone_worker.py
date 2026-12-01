"""Private per-action child. Only bridge.py may drive its checkpoint protocol."""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import json
import sys
from pathlib import Path
from typing import Any, Callable

from ..manifest import contained_file, file_hash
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
)


def read_tree(ui: Any) -> tuple[Any, bool]:
    """Read the UI tree and report an authentication challenge.

    Pinned legacy builds raise ``requires_auth`` from ``_root``; older builds
    return the tree, so the returned tree is scanned with the same words.
    """
    try:
        tree = ui._root()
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
    request = json.loads(sys.stdin.readline())
    payload, config = request["input"], request["config"]
    operation = request["operation"]
    def emit(message: dict[str, Any]) -> None:
        wire.write(json.dumps(message, ensure_ascii=False) + "\n")
        wire.flush()
    def step(name: str, call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        emit({"type": "step", "stepId": name})
        permission = json.loads(sys.stdin.readline())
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
    # Fixed module names in an operator-pinned source tree. No API-supplied code.
    root = Path(config["legacyPhoneRoot"]).resolve(strict=True)
    pins = config["legacyPhoneHashes"]
    files = {p.name: file_hash(p) for p in root.glob("*.py")}
    if not files or files != pins:
        raise RuntimeError("LEGACY_PHONE_VERSION_MISMATCH")
    sys.path.insert(0, str(root))
    with contextlib.redirect_stdout(sys.stderr):
        adapter = importlib.import_module("run_tk_post_win")
        pipeline = importlib.import_module("publish_pipeline")
        account = importlib.import_module("tk_account")
        controls = importlib.import_module("tk_daily_publish")
        adapter.install()
        # Legacy music verification uses a finally that dismisses its sheet.
        # Guard this actual cleanup exit in the isolated child, never its source.
        adapter._restore_editor = lambda ui: restore_editor(ui, tree_has_auth_challenge, adapter.nodes)
        serial = payload["deviceSerial"]
        name, profile = adapter.device_profiles.resolve_profile(serial=serial)
        adapter.set_active_profile(name, profile)
        adapter.set_expected_account(payload.get("accountName"))
        facts = {k: payload[k] for k in ("accountId", "deviceSerial", "productId") if k in payload}
        def observe() -> dict[str, Any]:
            run_id = payload.get("runId") or facts.get("runId")
            if not run_id:
                return {**facts, "verdict": "inconclusive", "reasonCode": "RUN_ID_REQUIRED"}
            code, report = pipeline._run(["verify", "--run-id", run_id, "--serial", serial])
            state = report.get("run", {})
            return {**facts, "runId": run_id, "legacyCode": code,
                    **publication_observation(state, payload["accountName"], code)}
        if operation == "publish_one":
            source = Path(config["sources"][payload["sourceId"]])
            video = contained_file(source, payload["relativePath"])
            if file_hash(video) != payload["sha256"]:
                raise RuntimeError("MATERIAL_HASH_CHANGED")
            remote = "erp_" + hashlib.sha256(payload["publicationKey"].encode()).hexdigest()[:32] + ".mp4"
            def prepare() -> dict[str, Any]:
                ui = adapter._ui_factory(serial=serial)
                _, captcha = read_tree(ui)
                if captcha:
                    return {**facts, "captchaDetected": True, "noInFlight": True}
                try:
                    switched = account.switch_account(serial, payload["accountName"])
                except Exception:
                    _, captcha = read_tree(ui)
                    if captcha:
                        return {**facts, "captchaDetected": True, "noInFlight": True}
                    raise
                if switched.get("account", "").lstrip("@") != payload["accountName"].lstrip("@"):
                    raise RuntimeError("ACCOUNT_IDENTITY_MISMATCH")
                pipeline.push_videos(serial, [{"path": video, "remote_name": remote}])
                media = pipeline.media_ids(serial).get(remote)
                if not media or not media.get("media_id"):
                    raise RuntimeError("MEDIA_NOT_VISIBLE")
                code, report = pipeline._run(["prepare", "--serial", serial, "--video-id", str(media["media_id"]),
                                             "--caption", payload["caption"]])
                state = report.get("run", {})
                if code != 0 or not state.get("run_id"):
                    _, captcha = read_tree(ui)
                    if captcha:
                        return {**facts, "captchaDetected": True, "noInFlight": True}
                    raise RuntimeError("PREPARE_NOT_CONFIRMED")
                return {**facts, "runId": state["run_id"], "prepared": True}
            facts.update(step("prepare", prepare))
            # The legacy CLI records its submission marker BEFORE click_publish.
            # Replace only that call in this isolated process with a grant checkpoint.
            original = adapter.tiktok_ui.TikTokUI.click_publish
            def click(ui: Any, state: dict[str, Any], folder: Path) -> Any:
                def once() -> dict[str, Any]:
                    original(ui, state, folder)
                    return {**facts, "submissionAttempted": True, "runId": state["run_id"]}
                return step("submit", once)
            adapter.tiktok_ui.TikTokUI.click_publish = click
            original_verify = adapter.tiktok_ui.TikTokUI.verify
            def verify(ui: Any, state: dict[str, Any], folder: Path) -> dict[str, Any]:
                def inspect_published() -> dict[str, Any]:
                    try:
                        return original_verify(ui, state, folder)
                    except Exception:
                        _, captcha = read_tree(ui)
                        if captcha:
                            return {**facts, "captchaDetected": True, "noInFlight": False}
                        raise
                return step("observe", inspect_published)
            adapter.tiktok_ui.TikTokUI.verify = verify
            code, report = pipeline._run(["publish", "--run-id", facts["runId"], "--serial", serial])
            state = report.get("run", {})
            facts.update(submissionAttempted=bool(state.get("submission_attempted_at")), legacyCode=code)
            facts.update(publication_observation(state, payload["accountName"], code))
            # A UI receipt without a platform ID cannot establish exact platform identity.
            result = {"outcome": "submitted" if facts["submissionAttempted"] else "unknown", "facts": facts}
        elif operation == "verify_submission":
            observed = step("observe", observe)
            # This outcome reports UI evidence only. The server keeps identity
            # unresolved until a strict marker scan supplies platformVideoId.
            result = {"outcome": "published_verified" if observed["verdict"] == "published" else "unknown", "facts": observed}
        elif operation in {"precheck_device", "verify_human_resolution"}:
            def inspect() -> dict[str, Any]:
                ui = adapter._ui_factory(serial=serial)
                tree, captcha = read_tree(ui)
                if captcha:
                    return {**facts, "captchaDetected": True, "deviceReady": False,
                            "noInFlight": True,
                            "reasonCode": "CAPTCHA_REQUIRES_HUMAN"}
                if tree is not None and tree_has_logged_out(tree):
                    # A logged-out account blocks the legacy roster navigation
                    # entirely; report it for human re-login instead of crashing.
                    shot_dir = config.get("screenshotDirectory") or Path(config["lockDirectory"]).parent / "screenshots"
                    screenshot = capture_screenshot(controls.adb, serial, shot_dir)
                    account_ids = payload.get("accountIds") or []
                    return {**facts, "captchaDetected": True, "accountLoggedOut": True,
                            "deviceReady": False, "noInFlight": True,
                            "reasonCode": "ACCOUNT_LOGGED_OUT",
                            **({"accountId": account_ids[0]} if len(account_ids) == 1 else {}),
                            **({"screenshotPath": screenshot} if screenshot else {})}
                if operation == "precheck_device":
                    originals = screen_settings(controls.adb, serial)
                    names = {str(n).lstrip("@").casefold() for n in account.list_accounts(serial)}
                    if not names:
                        # Single-account phones expose no switcher rows; the
                        # profile's current account is the roster evidence.
                        current = account.current_account(serial)
                        names = {str(current).lstrip("@").casefold()} if current else set()
                    snapshot = payload.get("accountsSnapshot", [])
                    expected = [a for a in snapshot if a.get("deviceSerial") == serial and a.get("enabled", True)]
                    observed = [a["accountId"] for a in expected
                                if a["accountName"].lstrip("@").casefold() in names]
                    ready = bool(expected) and len(observed) == len(expected)
                    return {**facts, "deviceReady": ready, "observedAccountIds": observed, "screenOriginals": originals,
                            "reasonCode": None if ready else "ACCOUNT_SNAPSHOT_NOT_CONFIRMED"}
                # A hold-resolution check must not navigate, switch, or close a
                # scene. Only accept the expected username already in this tree.
                texts = {str(n.get("text", "")).strip().casefold() for n in tree.iter()}
                return {**facts, "captchaAbsent": True, **human_identity(payload, texts)}
            observed = step("human_resolution" if operation == "verify_human_resolution" else "observe", inspect)
            passed = observed.get("deviceReady") if operation == "precheck_device" else observed.get("noInFlight")
            result = {"outcome": ("precheck_passed" if operation == "precheck_device" else "human_verified") if passed else "blocked",
                      "facts": observed, "reasonCode": observed.get("reasonCode")}
        elif operation == "closeout_device":
            def finish_phone() -> dict[str, Any]:
                _, captcha = read_tree(adapter._ui_factory(serial=serial))
                if captcha:
                    return {**facts, "captchaDetected": True, "noInFlight": True}
                sleep_key = getattr(controls, "inject_keyevent", None) or (
                    lambda s, key: controls.adb(s, ["shell", "input", "keyevent", key]))
                return {**facts, **closeout(controls.adb, serial, payload.get("screenOriginals"), sleep_key)}
            observed = step("closeout", finish_phone)
            complete = all(observed.get(key) is True for key in ("appClosed", "homeVisible", "screenRestored", "screenOff"))
            result = {"outcome": "closed_out" if complete else "unknown", "facts": observed}
        else:
            raise RuntimeError("OPERATION_UNSUPPORTED")
    emit({"type": "done", "result": result})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

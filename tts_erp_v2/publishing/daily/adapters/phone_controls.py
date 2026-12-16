"""Small phone checks with explicit read-back; no orchestration or retries."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

SETTINGS = {"timeout": ("system", "screen_off_timeout"),
            "stayOn": ("global", "stay_on_while_plugged_in")}
PACKAGE = "com.zhiliaoapp.musically"
# Same words the pinned legacy ``TikTokUI._root`` treats as an authentication
# challenge. Some legacy builds return that tree instead of raising, so the
# detector also scans a returned tree defensively.
AUTH_CHALLENGE = re.compile(
    r"身份验证|核实确实是你本人|验证码|验证你的身份|verification code|"
    r"verify (?:your|it.s)|log in to TikTok|登录 TikTok", re.IGNORECASE)
# Logged-out account dialogs ("账号状态 / 你的账号已退出登录，请尝试重新登录").
# Deliberately narrower than "退出登录", which also labels the settings button.
LOGGED_OUT = re.compile(
    r"已退出登录|请尝试重新登录|logged out|log back in|session expired", re.IGNORECASE)


def is_auth_challenge_error(error: BaseException) -> bool:
    return bool(getattr(error, "requires_auth", False))


def _tree_words(tree: Any) -> str:
    return "\n".join(str(node.get("text", "")) + " " + str(node.get("content-desc", ""))
                     for node in tree.iter("node"))


def tree_has_auth_challenge(tree: Any) -> bool:
    return bool(AUTH_CHALLENGE.search(_tree_words(tree)))


def tree_has_logged_out(tree: Any) -> bool:
    return bool(LOGGED_OUT.search(_tree_words(tree)))


# A composer, an upload or a challenge on screen means a write may still be
# in flight; only a settled screen proves the phone carries none.
COMPOSER_IDS = frozenset({"h8e", "e29", "q0w"})
IN_FLIGHT_WORDS = re.compile(
    r"上传中|正在上传|正在发布|发布中|uploading|publishing|processing", re.IGNORECASE)


def tree_is_idle(tree: Any) -> bool:
    """True when no composer, upload or challenge is on screen.

    This answers a question about the phone, not about the post: a run that
    was never submitted still leaves the phone idle, and the server must not
    quarantine a device forever because a post could not be found.
    """
    if tree is None:
        return False
    words = _tree_words(tree)
    if AUTH_CHALLENGE.search(words) or LOGGED_OUT.search(words) or IN_FLIGHT_WORDS.search(words):
        return False
    for node in tree.iter("node"):
        if (node.get("resource-id") or "").rsplit("/", 1)[-1] in COMPOSER_IDS:
            return False
    return True


def publication_observation(state: dict[str, Any], expected_name: str, code: int) -> dict[str, Any]:
    receipt = state.get("verify_receipt") or {}
    # The account is guaranteed by operations (one per phone); without an
    # expectation the receipt itself is the evidence.
    account_matches = not expected_name or (
        str(receipt.get("account", "")).lstrip("@").casefold() == expected_name.lstrip("@").casefold())
    posted = receipt.get("posted") is True and account_matches
    return {"verdict": "published" if posted else "inconclusive", "noInFlight": posted,
            "platformVideoId": receipt.get("platform_video_id") or receipt.get("item_id"),
            "observedAt": state.get("verified_at") or state.get("updated_at"),
            "musicStatus": "passed" if posted and code == 0 and receipt.get("verified_music") else "unknown",
            "uiReceipt": receipt}


def human_identity(payload: dict[str, Any], texts: set[str]) -> dict[str, Any]:
    """Identity is the device; only the no-in-flight proof still matters."""
    safe = payload.get("noInFlight") is True
    if payload.get("executionMode") == "inventory_v2":
        name = (payload.get("expectedAccount") or "").strip().removeprefix("@").casefold()
        matches = bool(name and "@" + name in texts)
        return {"observedAccount": name if matches else None, "incidentVersion": payload.get("incidentVersion"),
                "noInFlight": safe and matches, "reasonCode": None if matches and safe else "IDENTITY_NOT_VISIBLE"}
    return {"noInFlight": safe, "incidentVersion": payload.get("incidentVersion"),
            "reasonCode": None if safe else "INFLIGHT_REVIEW_REQUIRED"}


class CaptchaStop(BaseException):
    """Unwind legacy broad except Exception blocks without dismissing the scene."""


def restore_editor(ui: Any, challenge: Callable[..., Any], nodes: Callable[..., Any],
                   pause: Callable[[float], None] = time.sleep) -> bool:
    def read() -> Any:
        try:
            tree = ui._root()
        except Exception as error:
            if is_auth_challenge_error(error):
                raise CaptchaStop("CAPTCHA_REQUIRES_HUMAN") from error
            raise
        if challenge(tree):
            raise CaptchaStop("CAPTCHA_REQUIRES_HUMAN")
        return tree
    for _ in range(3):
        tree = read()
        if not nodes(tree, "g1z"):
            return True
        ui.device.press("back")
        pause(1.5)
        tree = read()
        if not nodes(tree, "g1z"):
            return True
        close = nodes(tree, "m0k", clickable=True)
        if len(close) == 1:
            ui._click(close[0])
            pause(1.5)
    return not nodes(read(), "g1z")


def screen_settings(adb: Callable[..., Any], serial: str) -> dict[str, str]:
    result = {}
    for name, (scope, key) in SETTINGS.items():
        code, value = adb(serial, ["shell", "settings", "get", scope, key])
        value = (value or "").strip()
        if code != 0 or not re.fullmatch(r"null|\d+", value):
            raise RuntimeError("SCREEN_ORIGINALS_UNREADABLE")
        result[name] = value
    return result


def capture_screenshot(adb: Callable[..., Any], serial: str, directory: Any) -> str | None:
    """Best-effort device screenshot for human-review evidence.

    Detection must never fail because a screenshot could not be captured.
    """
    try:
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        remote = f"/sdcard/tts_daily_{stamp}.png"
        code, _ = adb(serial, ["shell", "screencap", "-p", remote])
        if code != 0:
            return None
        local = folder / f"{serial}-{stamp}.png"
        code, _ = adb(serial, ["pull", remote, str(local)])
        adb(serial, ["shell", "rm", "-f", remote])
        if code != 0 or not local.is_file():
            return None
        return str(local)
    except Exception:  # noqa: BLE001 - screenshot capture is best-effort evidence
        return None


def closeout(adb: Callable[..., Any], serial: str, originals: Any,
             sleep_key: Callable[..., Any]) -> dict[str, bool]:
    # Missing originals are not equivalent to Android's explicit null setting.
    if not isinstance(originals, dict) or set(originals) != set(SETTINGS) or any(
        not isinstance(v, str) or not re.fullmatch(r"null|\d+", v) for v in originals.values()
    ):
        raise RuntimeError("SCREEN_ORIGINALS_UNAVAILABLE")
    for name, (scope, key) in SETTINGS.items():
        value = originals[name]
        if name == "stayOn" and value in {"0", "7"}:
            args = ["shell", "svc", "power", "stayon", "true" if value == "7" else "false"]
        else:
            args = ["shell", "settings", "delete" if value == "null" else "put", scope, key]
            if value != "null":
                args.append(value)
        adb(serial, args)
    restored = screen_settings(adb, serial) == originals
    if not restored:
        return {"appClosed": False, "homeVisible": False, "screenRestored": False, "screenOff": False}
    adb(serial, ["shell", "am", "force-stop", PACKAGE])
    code, pid = adb(serial, ["shell", "pidof", PACKAGE])
    closed = code in (0, 1) and not (pid or "").strip()
    _, launcher = adb(serial, ["shell", "cmd", "package", "resolve-activity", "--brief",
                              "-a", "android.intent.action.MAIN", "-c", "android.intent.category.HOME"])
    components = re.findall(r"([\w.]+/[\w.$]+)", launcher or "")
    home_code, _ = adb(serial, ["shell", "am", "start", "-a", "android.intent.action.MAIN",
                                "-c", "android.intent.category.HOME"])
    activity_code, activity = adb(serial, ["shell", "dumpsys", "activity", "activities"])
    home = bool(components) and home_code == activity_code == 0 and any(
        "mResumedActivity" in line and components[-1].split("/")[0] + "/" in line
        for line in (activity or "").splitlines()
    )
    # KEYCODE_SLEEP never wakes an already sleeping screen (unlike POWER toggle).
    if closed and home:
        sleep_key(serial, "KEYCODE_SLEEP")
    power_code, power = adb(serial, ["shell", "dumpsys", "power"])
    asleep = power_code == 0 and any(mark in (power or "") for mark in ("mWakefulness=Asleep", "mWakefulness=Dozing"))
    return {"appClosed": closed, "homeVisible": home, "screenRestored": restored, "screenOff": asleep}

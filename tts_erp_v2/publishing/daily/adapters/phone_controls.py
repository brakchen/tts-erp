"""Small phone checks with explicit read-back; no orchestration or retries."""

from __future__ import annotations

import re
import time
from typing import Any, Callable

SETTINGS = {"timeout": ("system", "screen_off_timeout"),
            "stayOn": ("global", "stay_on_while_plugged_in")}
PACKAGE = "com.zhiliaoapp.musically"
# Same words the pinned legacy ``TikTokUI._root`` treats as an authentication
# challenge. Some legacy builds return that tree instead of raising, so the
# detector also scans a returned tree defensively.
AUTH_CHALLENGE = re.compile(
    r"身份验证|核实确实是你本人|验证码|验证你的身份|verification code|"
    r"verify (?:your|it.s)|log in to TikTok|登录 TikTok", re.I)


def is_auth_challenge_error(error: BaseException) -> bool:
    return bool(getattr(error, "requires_auth", False))


def tree_has_auth_challenge(tree: Any) -> bool:
    words = "\n".join(str(node.get("text", "")) + " " + str(node.get("content-desc", ""))
                      for node in tree.iter("node"))
    return bool(AUTH_CHALLENGE.search(words))


def publication_observation(state: dict[str, Any], expected_name: str, code: int) -> dict[str, Any]:
    receipt = state.get("verify_receipt") or {}
    account_matches = bool(expected_name) and str(receipt.get("account", "")).lstrip("@").casefold() == expected_name.lstrip("@").casefold()
    posted = receipt.get("posted") is True and account_matches
    return {"verdict": "published" if posted else "inconclusive", "noInFlight": posted,
            "platformVideoId": receipt.get("platform_video_id") or receipt.get("item_id"),
            "observedAt": state.get("verified_at") or state.get("updated_at"),
            "musicStatus": "passed" if posted and code == 0 and receipt.get("verified_music") else "unknown",
            "uiReceipt": receipt}


def human_identity(payload: dict[str, Any], texts: set[str]) -> dict[str, Any]:
    snapshots = payload.get("accountsSnapshot", [])
    if payload.get("accountId") and payload.get("accountName"):
        snapshots = [{"accountId": payload["accountId"], "accountName": payload["accountName"]}]
    matches = [account for account in snapshots if account.get("accountName")
               and "@" + account["accountName"].lstrip("@").casefold() in texts]
    identified = len(matches) == 1
    safe = identified and payload.get("noInFlight") is True
    return {"accountId": matches[0]["accountId"] if identified else payload.get("accountId"),
            "noInFlight": safe, "incidentVersion": payload.get("incidentVersion"),
            "reasonCode": None if safe else "IDENTITY_AND_INFLIGHT_REVIEW_REQUIRED"}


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

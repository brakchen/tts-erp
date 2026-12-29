"""Risk policy from independent style/colour/body/ghost prompts and temporal evidence."""

from __future__ import annotations

from core import FAIL, NAMES, PASS, REPAIR


def strongest(meta: dict) -> list[tuple[int, int, str]]:
    import statistics

    windows = meta["windows"]
    t = meta["timeline"]
    fps = meta["fps"]
    faults = list(meta.get("motif", []))
    for field, reason in [("blank", "blank"), ("frozen", "freeze")]:
        idx = t.get(field, [])
        if field == "frozen" and len(idx) < round(0.8 * fps):
            continue
        if len(idx) < 2:
            continue
        for i in idx:
            if faults and faults[-1][1] == i and faults[-1][2] == reason:
                faults[-1] = (faults[-1][0], i + 1, reason)
            else:
                faults.append((i, i + 1, reason))

    def peak(k):
        return max(w["prob"][k] for w in windows)

    def rank(k):
        return max(windows, key=lambda w: w["prob"][k])

    def emit(w, k):
        faults.append((w["start"], w["end"], k))

    for w in windows:
        p = w["prob"]
        if w["contrast"] < 9:
            emit(w, "blank")
        elif p["color"] >= 0.25:
            emit(w, "color")
        elif p["style"] >= 0.50:
            emit(w, "style")
        elif p["ghost"] >= 0.85:
            emit(w, "ghost")
        elif p["body"] >= 0.50:
            emit(w, "body")
    if not faults:
        # Keep weak single-window spikes separate from persistent changes.
        motion = t["motion"]
        med = statistics.median(w["prob"]["body"] for w in windows)
        if peak("style") >= 0.20:
            emit(rank("style"), "style")
        elif (
            motion <= 8
            and peak("body") > 0.05
            and peak("body") > 3 * med
            and peak("ghost") > 0.075
        ):
            emit(rank("ghost"), "uncertain")
        elif motion > 20 and peak("body") >= 0.05 and peak("ghost") >= 0.075:
            emit(rank("body"), "uncertain")
        elif t["texture"] >= 0.10 and peak("ghost") >= 0.21:
            emit(rank("ghost"), "uncertain")
        elif peak("ghost") >= 0.20 and (t.get("frozen") or motion > 18):
            emit(rank("ghost"), "ghost")
        elif peak("body") > 0.3 and motion >= 18:
            emit(rank("body"), "body")
    return faults


def evaluate(meta: dict, minimum: float = 8, joins: int = 1) -> dict:
    fps = meta["fps"]
    n = meta["n"]
    raw = strongest(meta)
    expanded = []
    allowance = max(0, n - round(fps * minimum))
    selected = {a for a, b, k in raw if k in ("style", "color", "body", "ghost")}
    selected_windows = [w for w in meta["windows"] if w["start"] in selected]
    if len(selected_windows) == 3 and len(raw) == 3:
        first, middle, last = selected_windows
        if (
            first["end"] == middle["start"]
            and last["start"] == middle["end"]
            and max(first["prob"]["color"], last["prob"]["color"]) < 0.85
            and max(first["prob"]["style"], last["prob"]["style"]) < 0.75
        ):
            # Three neighboring weak windows often straddle the same short event.
            # Only shrink weak borders; a second pass still has to clear both sides.
            pad = round(fps * 1.5)
            raw = [(middle["start"] - pad, middle["end"] + pad, "color")]
    # Keep the guard band on the exposed cut boundaries only.
    merged = []
    for a, b, k in sorted(raw):
        if merged and a <= merged[-1][1]:
            x, y, reason = merged[-1]
            merged[-1] = (x, max(y, b), reason)
        else:
            merged.append((a, b, k))
    extra = max(0, allowance - sum(b - a for a, b, _ in merged))
    boundaries = sum((a > 0) + (b < n) for a, b, _ in merged)
    for a, b, k in merged:
        desired = 0.15 if k in ("blank", "freeze") else 1.1
        if k in ("uncertain", "body") and (a == 0 or b == n):
            desired = 2.0
        pad = min(round(fps * desired), extra // max(1, boundaries))
        before = pad if a > 0 else 0
        after = pad if b < n else 0
        if len(merged) == 1 and b - a >= 5 * fps and before and after:
            # Extend towards an adjacent window with residual color evidence.
            left = next(
                (w["prob"]["color"] for w in meta["windows"] if w["end"] == a), 0
            )
            right = next(
                (w["prob"]["color"] for w in meta["windows"] if w["start"] == b), 0
            )
            if left > right + 0.08:
                before, after = 2 * pad, 0
            elif right > left + 0.08:
                before, after = 0, 2 * pad
            elif selected_windows and len(selected_windows) == 2:
                first, last = selected_windows
                if first["prob"]["color"] > last["prob"]["color"]:
                    before, after = round(pad * 1.6), round(pad * 0.4)
        expanded.append((max(0, a - before), min(n, b + after), k))
    parts = []
    prev = 0
    for a, b, k in sorted(expanded):
        if a > prev:
            parts.append([prev, a])
        prev = max(prev, b)
    if prev < n:
        parts.append([prev, n])
    if raw:
        parts = sorted(
            sorted(
                [r for r in parts if r[1] - r[0] >= 1.25 * fps],
                key=lambda x: x[0] - x[1],
            )[: joins + 1]
        )
    seconds = sum(b - a for a, b in parts) / fps
    reason = "，".join(f"{a / fps:.2f}–{b / fps:.2f}s {NAMES[k]}" for a, b, k in raw)
    if seconds + 1e-5 < minimum:
        label = FAIL
        reason += ("，" if reason else "") + f"仅余 {seconds:.2f} 秒"
    elif raw:
        label = REPAIR
    else:
        label = PASS
        reason = "款式、颜色、人体、画面及连续帧检查未见明显异常"
    return {
        "verdict": label,
        "reason": reason,
        "parts": parts,
        "bad": raw,
        "retained": seconds,
    }

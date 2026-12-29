from __future__ import annotations

import cv2
import numpy as np


def streak(mask: np.ndarray) -> int:
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False].astype(np.int8)))
    return int((edges[1::2] - edges[::2]).max(initial=0))


def texture(im: np.ndarray) -> float:
    # Repeating high-contrast graphics on a reference require a print check.
    y = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY).astype("float32")
    y = y[22:123, 40:120]
    z = y - cv2.GaussianBlur(y, (9, 9), 2)
    spectrum = (
        np.abs(np.fft.rfft2(z * np.outer(np.hanning(len(z)), np.hanning(z.shape[1]))))
        ** 2
    )
    return round(float(spectrum.max() / max(1.0, spectrum.sum())), 5)


def flags(imgs: list, fps: float, ref: np.ndarray | None) -> dict:
    # Fixed dimensions allow a per-frame guard without additional GPU requests.
    frames = np.stack(
        [cv2.resize(x, (64, 112), interpolation=cv2.INTER_AREA) for x in imgs]
    )
    gray = np.stack([cv2.cvtColor(x, cv2.COLOR_BGR2GRAY) for x in frames])
    blank = gray[:, 8:-8, 8:-8].std((1, 2)) < 4.0
    diff = np.r_[255, np.abs(np.diff(gray.astype("int16"), axis=0)).mean((1, 2))]
    duplicate = diff < 0.65
    freeze = max(3, round(fps * 0.58))
    static = np.zeros_like(blank)
    edges = np.flatnonzero(np.diff(np.r_[False, duplicate, False].astype(np.int8)))
    for a, b in zip(edges[::2], edges[1::2]):
        if b - a >= freeze:
            static[a:b] = True
    # Count sustained, simultaneous changes along a hard compositing boundary.
    change = np.abs(np.diff(frames.astype("int16"), axis=0)).mean(3)
    dx = np.abs(np.diff(change, axis=2))
    dy = np.abs(np.diff(change, axis=1))

    def crease(z):
        length = z.shape[1]
        blur = cv2.boxFilter(z.astype("float32"), -1, (1, max(6, length // 5)))
        col = np.max(blur[:, :, 6:-6], axis=1)
        return (np.max(col, axis=1), np.argmax(col, axis=1) + 6)

    hx, x = crease(dx)
    hy, y = crease(dy.transpose(0, 2, 1))
    seam = np.minimum(hx, hy)
    repeat = np.zeros(len(gray))
    for a in np.argsort(-seam)[:12]:
        b = np.arange(len(x))
        m = (
            (b - a >= max(4, fps * 0.32))
            & (b - a < fps * 3.1)
            & (np.abs(x - x[a]) <= 1)
            & (np.abs(y - y[a]) <= 1)
        )
        for j in b[m]:
            repeat[a + 1] = max(repeat[a + 1], min(seam[a], seam[j]))
    return {
        "blank": np.flatnonzero(blank).tolist(),
        "frozen": np.flatnonzero(static).tolist(),
        "seam": {
            str(k): round(float(repeat[k]), 2) for k in np.flatnonzero(repeat > 8)
        },
        "motion": round(float(np.percentile(diff[1:], 95)), 2) if len(diff) > 1 else 0,
        "texture": texture(ref) if ref is not None else 0,
    }


def continuity(imgs: list, fps: float) -> str:
    """Check for a brief unintended shot or a sustained lower-body change after a cut."""
    gray = np.stack(
        [
            cv2.cvtColor(
                cv2.resize(f, (48, 86), interpolation=cv2.INTER_AREA),
                cv2.COLOR_BGR2GRAY,
            )
            for f in imgs
        ]
    )
    changes = np.abs(np.diff(gray.astype(np.float32), axis=0)).mean((1, 2))
    cuts = np.flatnonzero(changes >= 35) + 1
    if not cuts.size:
        return ""
    shots = np.diff(np.r_[0, cuts, len(gray)])
    if shots.min() < fps * 0.40:
        return "剪辑后出现不足 0.4 秒的突变镜头"
    # Ignore individual shadow or hand occlusions. A multi-shot change must
    # persist in both directions and span a large fraction of the luma range.
    light = np.median(gray[:, 66:79, 18:30], axis=(1, 2))
    step = max(1, round(fps / 2))
    blocks = len(light) // step
    level = np.median(light[: blocks * step].reshape(blocks, step), axis=1)
    if streak(level < 40) >= 3 and streak(level > 85) >= 3 and np.ptp(level) > 75:
        return "剪辑后下装区域持续明暗突变，需核对服装和镜头连续性"
    return ""

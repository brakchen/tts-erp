"""A second view focused on the upper garment, sampled across the whole clip."""

from __future__ import annotations

import base64
import json

import cv2
import numpy as np


def panel(imgs: list, ref: np.ndarray) -> np.ndarray:
    tiles = [cv2.resize(ref[0:160, :], (192, 192))]
    for section in np.array_split(np.arange(len(imgs)), 5):
        im = imgs[int(section[len(section) // 2])]
        tiles.append(
            cv2.resize(im[57:183, 17:143], (192, 192), interpolation=cv2.INTER_CUBIC)
        )
    return np.vstack([np.hstack(tiles[:3]), np.hstack(tiles[3:])])


def ask_print(engine, im: np.ndarray) -> dict:
    data = base64.b64encode(cv2.imencode(".png", im)[1]).decode()
    query = {
        "images": ["data:image/png;base64," + data],
        "state": "左上是目标商品上半身，后五格是五个时刻的上衣局部放大。只看上衣可见部分，忽略配饰、姿势和下装。",
        "questions": {
            "print": {
                "type": "choice",
                "instructions": "对照商品，检查同一件衣服上是否同时出现两套不相干的印花、模板图案残留、主要图形或色块跳变。注意袖子、腹部和胸前。正常模糊、光照和小字变化不算。",
                "criteria": {
                    "mixed": "同一画面出现明显不属于目标商品的另一套花纹或大字母，或者主要图案变化",
                    "different": "上衣类别、袖长、领口或颜色与商品显著不同",
                    "normal": "可见的上衣与商品基本一致",
                },
            }
        },
    }
    engine.p.stdin.write((json.dumps(query, ensure_ascii=False) + "\n").encode())
    engine.p.stdin.flush()
    return engine.receive()["answers"]["print"]["probabilities"]


def _motif(patch: np.ndarray) -> tuple[float, float, float]:
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY).astype("float32")
    detail = gray - cv2.GaussianBlur(gray, (13, 13), 2.5)
    detail = detail * np.outer(np.hanning(len(gray)), np.hanning(gray.shape[1]))
    ac = np.fft.ifft2(np.abs(np.fft.fft2(detail)) ** 2).real
    ac = ac / (ac[0, 0] + 1e-8)
    repetition = min(float(np.max(ac[:3, 5:30])), float(np.max(ac[5:30, :3])))
    x, y = cv2.Sobel(gray, -1, 1, 0), cv2.Sobel(gray, -1, 0, 1)
    strength = np.hypot(x, y)
    axis = float(np.average(np.cos(2 * np.arctan2(y, x)), weights=strength + 0.1))
    return repetition, float(strength.mean()), axis


def motif_changes(im: np.ndarray, n: int) -> list:
    # Only two-dimensional repeat patterns. A striped or plain shirt has no
    # comparable repeat in both directions. Require matching and divergent views.
    # A uniform white reference can hide a sustained warm replacement on sleeves.
    # Require a contrasting cool view in the same clip to limit lighting bias.
    patch = im[40:134, 58:134].astype("float32")
    neutral = (patch.mean(2) > 173) & (np.ptp(patch, axis=2) < 20)
    if neutral.mean() > 0.95:
        warmth = []
        for i in range(1, 6):
            tile = im[i // 3 * 192 :][:192, i % 3 * 192 :][:, :192].astype("float32")
            mid = tile[84:170, 38:154]
            warmth.append(float(np.median(mid[:, :, 2] - mid[:, :, 0])))
        warm = [i for i, x in enumerate(warmth) if x >= 4]
        if len(warm) >= 3 and min(warmth) < 0 and max(warmth) - min(warmth) > 10:
            return [[round(i * n / 5), round((i + 1) * n / 5), "color"] for i in warm]
    rep, energy, angle = _motif(im[30:150, 48:144])
    if rep < 0.35 or abs(angle) > 0.30 or energy < 35:
        return []
    divergent = []
    aligned = 0
    for i in range(1, 6):
        tile = im[i // 3 * 192 :][:192, i % 3 * 192 :][:, :192]
        _, strength, direction = _motif(tile[110:182, 48:144])
        if strength < 0.70 * energy:
            continue
        delta = abs(direction - angle)
        if delta < 0.12:
            aligned += 1
        if delta > 0.22:
            divergent.append([round((i - 1) * n / 5), round(i * n / 5), "texture"])
    return divergent if aligned and len(divergent) >= 2 else []

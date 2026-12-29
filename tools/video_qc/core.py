"""Local video-only inference. No benchmark labels or prior predictions are read."""

from __future__ import annotations

import hashlib
import json
import math
import os
import queue
import subprocess as sp
import threading
import time
import urllib.request
from pathlib import Path

import cv2
import numpy as np

CODE = Path(__file__).resolve().parent
_runtime = CODE / "runtime.json"
_local = json.loads(_runtime.read_text("utf-8-sig")) if _runtime.exists() else {}
HOME = Path(os.environ.get("TTS_QC_HOME", _local.get("stateDirectory", CODE))).resolve()
ROOT = Path(os.environ.get("TTS_DECISION_ROOT", HOME.parent)).resolve()
MEDIA = Path(
    os.environ.get(
        "COMFY_OUTPUT", _local.get("input", str(Path.home() / "Videos" / "ComfyUI"))
    )
)
BIN = Path(
    os.environ.get("QC_FFMPEG_BIN", _local.get("ffmpegBin", str(MEDIA.parent / "bin")))
)
FLAGS = sp.CREATE_NO_WINDOW
cv2.setNumThreads(1)


def sha(p):
    with open(p, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def dump(p, obj):
    tmp = p.with_suffix(".part")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), "utf8")
    tmp.replace(p)


def read(p):
    return json.loads(p.read_text("utf8"))


def ref_for(p: Path) -> Path | None:
    for suffix in (".ref.png", ".ref.jpg", ".ref.jpeg", ".ref.webp"):
        f = p.with_suffix(suffix)
        if f.is_file():
            return f
    catalog = HOME / "reference-map.json"
    if catalog.exists():
        entry = read(catalog).get(str(p.resolve()))
        if entry and Path(entry).is_file():
            return Path(entry)
    return None


def gpu():
    r = sp.check_output(
        [
            "nvidia-smi",
            "--query-gpu=memory.free,utilization.gpu",
            "--format=csv,noheader,nounits",
            "-i",
            "0",
        ],
        creationflags=FLAGS,
        timeout=8,
        text=True,
    )
    return list(map(int, r.strip().split(",")))


def busy():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8188/queue", timeout=0.45) as r:
            v = json.load(r)
            return bool(v.get("queue_running") or v.get("queue_pending"))
    except OSError:
        return False


class Engine:
    def __init__(self):
        import msvcrt

        self.lock = (HOME / "inference.lock").open("a+b")
        try:
            msvcrt.locking(self.lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            self.lock.close()
            raise RuntimeError("质检模型已被其他进程占用") from None
        try:
            self.start()
        except BaseException:
            self.lock.close()
            raise

    def start(self):
        env = os.environ.copy()
        env.setdefault("SENSENOVA_DECISION_MAX_CTX", "4096")
        cuda = (
            Path(
                env.get(
                    "CUDA_PATH",
                    r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v13.1",
                )
            )
            / "bin"
        )
        env["PATH"] = str(cuda / "x64") + ";" + str(cuda) + ";" + env["PATH"]
        with open(HOME / "gpu.log", "ab") as log:
            self.p = sp.Popen(
                [
                    str(ROOT / "build/bin/sensenova-decision-infer.exe"),
                    "models/SenseNova-Decision-4B-Q4_K_M.gguf",
                    "models/mmproj-SenseNova-Decision-4B-F16.gguf",
                    "--worker",
                ],
                cwd=ROOT,
                env=env,
                stdin=sp.PIPE,
                stdout=sp.PIPE,
                stderr=log,
                creationflags=FLAGS,
            )
        self.q = queue.Queue()

        def reader():
            for line in self.p.stdout:
                self.q.put(line)
            self.q.put(None)

        threading.Thread(target=reader, daemon=True).start()
        try:
            if not self.receive().get("ready"):
                raise RuntimeError("引擎未就绪")
        except BaseException:
            self.close()
            raise

    def receive(self):
        try:
            line = self.q.get(timeout=90)
        except queue.Empty:
            raise TimeoutError("推理超时")
        if not line:
            raise RuntimeError("推理进程退出，请检查 gpu.log")
        r = json.loads(line)
        if "error" in r:
            raise RuntimeError(str(r)[:300])
        return r

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(5)
        except (OSError, sp.SubprocessError):
            self.p.kill()
            self.p.wait()
        finally:
            self.lock.close()


def fit(f, w=160, h=288):
    a, b = f.shape[:2]
    s = min(w / b, h / a)
    x, y = round(b * s), round(a * s)
    im = np.full((h, w, 3), 200, np.uint8)
    im[(h - y) // 2 : (h - y) // 2 + y, (w - x) // 2 : (w - x) // 2 + x] = cv2.resize(
        f, (x, y), interpolation=cv2.INTER_LINEAR
    )
    return im


def prepare(p, ref):
    t = time.perf_counter()
    cap = cv2.VideoCapture(str(p), cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 3])
    fps = cap.get(cv2.CAP_PROP_FPS)
    expected = cap.get(cv2.CAP_PROP_FRAME_COUNT)
    imgs = []
    try:
        while True:
            ok, f = cap.read()
            if not ok:
                break
            imgs.append(fit(f))
            if len(imgs) > 3000:
                raise ValueError("超出短片上限3000帧")
    finally:
        cap.release()
    n = len(imgs)
    if not n or not fps or n + max(3, n * 0.015) < expected:
        raise ValueError("视频帧无法完整解码")
    target = (
        fit(cv2.imdecode(np.fromfile(ref, dtype=np.uint8), cv2.IMREAD_COLOR))
        if ref
        else None
    )
    v = np.array(
        [cv2.resize(f, (24, 40), interpolation=cv2.INTER_AREA) for f in imgs],
        np.float32,
    )
    change = np.zeros(n)
    if n > 2:
        change[1:-1] = np.abs(v[2:] + v[:-2] - 2 * v[1:-1]).mean((1, 2, 3))
    windows = []
    grids = []
    for loc in np.array_split(np.arange(n), min(n, max(1, math.ceil(n / fps / 3.05)))):
        start, end = int(loc[0]), int(loc[-1]) + 1
        scores = change.copy()
        ix = [int(loc[round((len(loc) - 1) * u)]) for u in [0.03, 0.48, 0.96]]
        for k in range(2 if ref else 3):
            for j in ix:
                scores[max(0, j - round(0.19 * fps)) : j + round(0.19 * fps) + 1] = -1
            j = int(loc[np.argmax(scores[loc])])
            if scores[j] < 0:
                j = int(loc[len(loc) // 2])
            ix.append(j)
        ix.sort()
        tiles = ([target] if ref else []) + [imgs[i] for i in ix]
        grids.append(np.vstack([np.hstack(tiles[:3]), np.hstack(tiles[3:])]))
        windows.append(
            {
                "start": start,
                "end": end,
                "ix": ix,
                "contrast": round(float(np.median(v[loc].std((1, 2)).mean(1))), 2),
            }
        )
    meta = {
        "n": n,
        "fps": fps,
        "duration": n / fps,
        "ref": str(ref or ""),
        "windows": windows,
        "decode": time.perf_counter() - t,
    }
    return meta, grids, imgs


def run(meta, grids, ask):
    for w, g in zip(meta["windows"], grids):
        t = time.perf_counter()
        w["prob"] = ask(g, bool(meta["ref"]))
        w["sec"] = time.perf_counter() - t
    meta["infer"] = sum(w["sec"] for w in meta["windows"])
    return meta


PASS, REPAIR, FAIL = "通过", "可修复", "不通过"
NAMES = {
    "cloth": "上衣不一致",
    "body": "人体结构异常",
    "ghost": "重影或画面破损",
    "blank": "画面缺少有效内容",
    "style": "领口、袖长或门襟异常",
    "color": "上衣主色或印花变化",
    "freeze": "连续画面冻结",
    "seam": "异常拼接",
    "uncertain": "时序或人体细节疑似异常",
    "texture": "复杂图案存在不一致风险",
}


def probe(p):
    return json.loads(
        sp.check_output(
            [
                str(BIN / "ffprobe.exe"),
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,duration,avg_frame_rate,r_frame_rate,start_time",
                "-of",
                "json",
                str(p),
            ],
            timeout=45,
            creationflags=FLAGS,
        )
    )["streams"]


def render(p, out, parts, fps):
    from fractions import Fraction

    streams = probe(p)
    v = next(s for s in streams if s["codec_type"] == "video")
    audio = any(s["codec_type"] == "audio" for s in streams)
    if (
        v["avg_frame_rate"] != "0/0"
        and abs(float(Fraction(v["avg_frame_rate"])) - fps) > 0.15
    ):
        raise ValueError("帧率不匹配，暂停裁剪")
    ops = []
    links = ""
    for i, (s, e) in enumerate(parts):
        ops.append(
            f"[0:v:0]trim=start_frame={s}:end_frame={e},setpts=PTS-STARTPTS[v{i}]"
        )
        links += f"[v{i}]"
        if audio:
            ops.append(
                f"[0:a:0]atrim=start={s / fps:.8f}:end={e / fps:.8f},asetpts=PTS-STARTPTS,apad=whole_dur={(e - s) / fps:.8f},atrim=duration={(e - s) / fps:.8f}[a{i}]"
            )
            links += f"[a{i}]"
    ops.append(
        links
        + f"concat=n={len(parts)}:v=1:a={int(audio)}[outv]"
        + ("[outa]" if audio else "")
    )
    tmp = out.with_suffix(".partial.mp4")
    cmd = [
        str(BIN / "ffmpeg.exe"),
        "-v",
        "error",
        "-nostdin",
        "-y",
        "-threads",
        "3",
        "-i",
        str(p),
        "-filter_complex",
        ";".join(ops),
        "-map",
        "[outv]",
    ]
    if audio:
        cmd += ["-map", "[outa]", "-c:a", "aac", "-b:a", "160k"]
    cmd += [
        "-c:v",
        "libx264",
        "-threads",
        "4",
        "-crf",
        "17",
        "-preset",
        "veryfast",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(tmp),
    ]
    r = sp.run(cmd, check=False, capture_output=True, timeout=300, creationflags=FLAGS)
    if r.returncode:
        raise RuntimeError(r.stderr.decode("utf8", "replace")[-400:])
    streams = probe(tmp)
    v = next(s for s in streams if s["codec_type"] == "video")
    if abs(float(v["duration"]) - sum(e - s for s, e in parts) / fps) > max(
        0.1, 2 / fps
    ):
        raise ValueError("裁剪时长不符")
    if audio and not any(s["codec_type"] == "audio" for s in streams):
        raise ValueError("音轨缺失")
    tmp.replace(out)

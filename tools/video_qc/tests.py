from __future__ import annotations

import subprocess as sp
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import numpy as np
from agent import DEFAULT, Worker, recover, scan, update
from core import BIN, FAIL, FLAGS, PASS, REPAIR, dump, probe, read, render, sha
from decision import cleared, evaluate
from sync import Link
from temporal import continuity


def fake(ok):
    return {
        "start": 0,
        "end": 72,
        "contrast": 50,
        "prob": {"style": 1 - ok, "color": 0, "ghost": 0, "body": 0},
    }


def check():
    for bad, want in [([], PASS), ([2], REPAIR), ([1, 3], FAIL), ([0, 1, 2], FAIL)]:
        ws = [
            dict(fake(0.01 if i in bad else 0.95), start=72 * i, end=72 * (i + 1))
            for i in range(5)
        ]
        assert (
            evaluate(
                {
                    "fps": 24,
                    "n": 360,
                    "windows": ws,
                    "timeline": {"motion": 10, "texture": 0},
                }
            )["verdict"]
            == want
        )
    first = fake(1)
    source = {
        "meta": {"windows": [first]},
        "parts": [[0, 50]],
        "bad": [[72, 144, "uncertain"]],
    }
    candidate = {"meta": {"windows": [fake(1)]}, "verdict": PASS, "reason": "ok"}
    assert cleared(source, candidate)[0]
    first["prob"]["ghost"] = 0.18
    assert not cleared(source, candidate)[0]
    first["prob"]["ghost"] = 0
    candidate["meta"]["windows"][0]["prob"]["color"] = 0.10
    assert not cleared(source, candidate)[0]
    dark = np.full((288, 160, 3), 20, dtype=np.uint8)
    light = np.full_like(dark, 180)
    assert not continuity([dark] * 96, 24)
    assert continuity([dark] * 96 + [light] * 4, 24)
    assert continuity([dark] * 96 + [light] * 96, 24)
    assert continuity([dark] * 96 + [light] + [dark] * 96, 24)
    print("decision cases OK")
    with TemporaryDirectory() as f:
        base = Path(f)
        root = base / "input"
        root.mkdir()
        cfg = DEFAULT | {"input": str(root), "stable": 0}
        dump(base / "config.json", cfg)
        w = Worker(base)
        c = w.c
        with (
            patch("sync.subprocess.check_output", return_value="TEST_GPU"),
            patch("sync.gpu", return_value=[123, 0]),
        ):
            api = Mock()
            link = Link(
                c,
                {"id": "TEST_node", "url": "https://example.com", "name": "test"},
                api,
                base,
                "TEST",
            )
            beat = threading.Event()

            def acknowledge(path, body):
                if (
                    path == "heartbeat"
                    and body["nodeId"] == "TEST_node"
                    and body["jobId"] == "TEST_job"
                    and body["lease"] == "TEST_lease"
                ):
                    beat.set()
                return {"enabled": True, "renewed": body["status"] == "download"}

            api.post.side_effect = acknowledge
            with link.transfer_heartbeat(
                "TEST_job", "TEST_lease", "download", interval=0.01
            ):
                assert beat.wait(2)
            beat.clear()
            try:
                with link.transfer_heartbeat(
                    "TEST_job", "TEST_lease", "upload", interval=0.01
                ):
                    assert beat.wait(2)
            except RuntimeError as e:
                assert "租约失效" in str(e)
            else:
                raise AssertionError("Lost lease should stop publication")
            print("transfer heartbeat and stale lease OK")
        x = root / "old.mp4"
        x.write_bytes(b"old")
        scan(c, cfg, True)
        cfg["exclude"] = ["fixtures/*", "example.mp4"]
        (root / "fixtures").mkdir()
        (root / "fixtures/clip.mp4").write_bytes(b"fixture")
        (root / "example.mp4").write_bytes(b"example")
        y = root / "video.mp4"
        y.write_bytes(b"first")
        scan(c, cfg)
        y.write_bytes(b"latest")
        scan(c, cfg)
        assert c.execute("select count(*) from jobs").fetchone()[0] == 0
        scan(c, cfg)
        scan(c, cfg)
        assert c.execute("select count(*) from jobs").fetchone()[0] == 1
        update(c, 1, state="repairing")
        c.close()
        w = Worker(base)
        recover(w.c)
        assert w.c.execute("select state from jobs").fetchone()[0] == "queued"
        print("baseline, stable scan, dedup, restart OK")
        model = Mock()
        w.model = model
        with patch("agent.busy", return_value=True):
            assert not w.guard()
            model.close.assert_called_once()
        with (
            patch("agent.busy", return_value=False),
            patch("agent.gpu", return_value=[100, 1]),
        ):
            assert not w.guard()
        dump(base / "config.json", cfg | {"paused": True})
        w.step()
        assert read(base / "state.json")["message"] == "已暂停"
        (base / "stop").touch()
        w.loop()
        print("ComfyUI simulated queue, GPU guard, pause, stop OK")
        p = base / "audio.mp4"
        sp.run(
            [
                str(BIN / "ffmpeg.exe"),
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=256x448:duration=12:rate=24",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=sample_rate=44100:channel_layout=stereo",
                "-t",
                "12",
                "-c:v",
                "libx264",
                "-c:a",
                "aac",
                str(p),
            ],
            check=True,
            creationflags=FLAGS,
        )
        orig = sha(p)
        clip = base / "clip.mp4"
        render(p, clip, [(0, 96), (168, 288)], 24)
        assert all(abs(float(s["duration"]) - 9) < 0.1 for s in probe(clip))
        assert sha(p) == orig
        print("A/V join OK", probe(clip))


if __name__ == "__main__":
    check()

"""Persistent local worker. Optional outbound ERP connection."""

from __future__ import annotations

import ctypes
import hashlib
import json
import logging
import msvcrt
import os
import re
import sqlite3
import subprocess as sp
import threading
import time
from pathlib import Path

import cv2
import numpy as np
from core import (
    FAIL,
    HOME,
    MEDIA,
    PASS,
    REPAIR,
    Engine,
    busy,
    dump,
    gpu,
    prepare,
    read,
    ref_for,
    render,
    run,
    sha,
)
from decision import cleared, evaluate
from print_probe import motif_changes, panel
from split import ask_split
from sync import install, options, run_link, settings
from temporal import continuity, flags

DEFAULT = {
    "input": str(MEDIA),
    "minimum": 8.0,
    "stable": 30,
    "poll": 12,
    "auto_repair": True,
    "min_free": 4300,
    "max_gpu": 65,
    "idle": 30,
    "threshold": 0.50,
    "joins": 1,
    "require_ref": False,
    "paused": False,
    "exclude": [],
}
VERSION = "v2.2.1"


def config(base=HOME):
    return (
        DEFAULT | read(base / "config.json")
        if (base / "config.json").exists()
        else DEFAULT.copy()
    )


def db(base=HOME):
    c = sqlite3.connect(base / "queue.sqlite", timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("pragma journal_mode=WAL")
    c.executescript("""
 CREATE TABLE IF NOT EXISTS seen(path TEXT PRIMARY KEY, stamp TEXT, changed REAL, queued INT);
 CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY,path TEXT,stamp TEXT,state TEXT,created REAL,updated REAL,jobkey TEXT,verdict TEXT,final TEXT,reason TEXT,dir TEXT,error TEXT,attempt INT DEFAULT 0);
 CREATE INDEX IF NOT EXISTS bykey ON jobs(jobkey);
 CREATE TABLE IF NOT EXISTS props(key TEXT PRIMARY KEY,value TEXT);
 """)
    install(c)
    return c


def stamp(p):
    st = p.stat()
    return str(st.st_size) + "-" + str(st.st_mtime_ns)


def candidate(p):
    rel = "/" + p.as_posix().lower()
    return p.suffix.lower() in (
        ".mp4",
        ".mkv",
        ".mov",
        ".avi",
        ".m4v",
        ".webm",
    ) and not re.search(
        r"/(media|input|pairs|cases|qa|metrics|cache|selftest|temp|references|ref)/|/(template|source|preview)|compare|comparison|panel|side-by-side|\.partial\.",
        rel,
    )


def enqueue(c, p):
    p = Path(p).resolve()
    t = time.time()
    with c:
        c.execute(
            "INSERT INTO jobs(path,stamp,state,created,updated) VALUES(?,?,'queued',?,?)",
            (str(p), stamp(p), t, t),
        )
        c.execute("INSERT OR REPLACE INTO seen VALUES(?,?,?,1)", (str(p), stamp(p), t))


def scan(c, cfg, baseline=False):
    root = Path(cfg["input"])
    if not root.is_dir():
        raise FileNotFoundError(root)
    if HOME.is_relative_to(root.resolve()):
        raise ValueError("监控目录不可包含质检工具目录")
    t = time.time()
    files = []
    exclusions = cfg.get("exclude", [])
    if not isinstance(exclusions, list) or not all(
        isinstance(x, str) and x for x in exclusions
    ):
        raise ValueError("exclude 需为文件路径匹配规则列表")
    for p in root.rglob("*"):
        if (
            candidate(p.relative_to(root))
            and not any(p.relative_to(root).match(pattern) for pattern in exclusions)
            and p.is_file()
            and not p.resolve().is_relative_to(HOME)
        ):
            try:
                files.append((str(p.resolve()), stamp(p)))
            except FileNotFoundError:
                pass
    with c:
        for path, v in files:
            r = c.execute("select * from seen where path=?", (path,)).fetchone()
            if not r or v != r["stamp"]:
                c.execute(
                    "insert or replace into seen values(?,?,?,?)",
                    (path, v, t, int(baseline)),
                )
            elif not baseline and not r["queued"] and t - r["changed"] >= cfg["stable"]:
                c.execute(
                    "insert into jobs(path,stamp,state,created,updated) values(?,?,'queued',?,?)",
                    (path, v, t, t),
                )
                c.execute("update seen set queued=1 where path=?", (path,))
        c.execute("insert or replace into props values('root',?)", (str(root),))
    return len(files)


def recover(c):
    with c:
        c.execute(
            "update jobs set state='queued',error='中断后自动恢复' where state in ('running','repairing','checking')"
        )


def update(c, j, **kw):
    kw["updated"] = time.time()
    with c:
        c.execute(
            "update jobs set " + ",".join(k + "=?" for k in kw) + " where id=?",
            (*kw.values(), j),
        )


class Stop(Exception):
    pass


class Worker:
    def __init__(self, base=HOME):
        self.base = base
        self.c = db(base)
        self.model = None
        self.used = 0
        self.idle = 0
        self.job = None
        self.lastgpu = 0
        self.calls = 0
        self.cfg = config(base)
        self.gpuinfo = []

    def beat(self, msg):
        dump(
            self.base / "state.json",
            {
                "pid": os.getpid(),
                "time": time.time(),
                "message": msg,
                "job": self.job,
                "gpu": self.gpuinfo,
                "resident": self.model is not None,
            },
        )

    def release(self):
        if self.model:
            self.model.close()
            self.model = None
            self.calls = 0

    def guard(self):
        if (self.base / "stop").exists():
            raise Stop()
        if self.calls >= 40:
            self.release()
            self.calls = 0
        # Monitor Windows commit headroom separately from GPU free memory.
        stats = (ctypes.c_ulonglong * 8)()
        stats[0] = ctypes.sizeof(stats)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stats)):
            commit = stats[4] // 1048576
            if commit < (1000 if self.model else 6500):
                self.release()
                self.beat("等待系统可用内存")
                return False
        if (self.base / "stop").exists():
            raise Stop()
        if config(self.base)["paused"]:
            self.release()
            self.beat("已暂停")
            return False
        if busy():
            self.release()
            self.beat("等待 ComfyUI 完成")
            return False
        if time.time() - self.lastgpu > 2 or self.model is None:
            self.gpuinfo = gpu()
            self.lastgpu = time.time()
        free, load = self.gpuinfo
        if free < (500 if self.model else self.cfg["min_free"]) or (
            self.model is None and load > self.cfg["max_gpu"]
        ):
            self.release()
            self.beat("等待空闲显卡")
            return False
        return True

    def ask(self, g, ref):
        while True:
            while not self.guard():
                time.sleep(3)
            if self.model is not None:
                break
            self.beat("加载模型")
            try:
                self.model = Engine()
            except RuntimeError as exc:
                if "已被其他进程占用" not in str(exc):
                    raise
                self.beat("等待本机其他质检进程")
                time.sleep(4)
                continue
            break
        self.beat("模型推理")
        result = ask_split(self.model, g, ref)
        self.used = time.time()
        self.calls += 1
        return result

    def detect(self, p, ref, dest, *, recheck=False):
        if dest.exists():
            return read(dest)
        if self.model and busy():
            self.release()
        self.beat("解码抽帧")
        m, grids, imgs = prepare(p, ref)
        m["timeline"] = flags(imgs, m["fps"], grids[0][:288, :160] if ref else None)
        if ref and len(imgs) >= 5:
            m["motif"] = motif_changes(panel(imgs, grids[0][:288, :160]), len(imgs))
        if recheck:
            m["continuity"] = continuity(imgs, m["fps"])
        del imgs
        run(m, grids, self.ask)
        cv2.imwrite(str(dest.with_suffix(".jpg")), np.vstack(grids))
        result = {"meta": m, **evaluate(m, self.cfg["minimum"], self.cfg["joins"])}
        dump(dest, result)
        return result

    def process(self, r):
        started = time.perf_counter()
        j = r["id"]
        p = Path(r["path"])
        self.job = j
        if r["policy"]:
            self.cfg.update(options(json.loads(r["policy"])))
        policy = json.dumps(settings(self.cfg), sort_keys=True)
        update(self.c, j, policy=policy)
        update(self.c, j, state="running", error="")
        self.beat("校验素材")
        if stamp(p) != r["stamp"]:
            raise ValueError("文件已发生变化，等待新版本")
        ref = ref_for(p)
        if self.cfg["require_ref"] and not ref:
            raise ValueError("任务要求提供商品图")
        digest = sha(p)
        refsum = sha(ref) if ref else ""
        key = hashlib.sha256(
            json.dumps([VERSION, digest, refsum, policy]).encode()
        ).hexdigest()
        folder = self.base / "output" / key
        folder.mkdir(parents=True, exist_ok=True)
        update(self.c, j, jobkey=key, dir=str(folder))
        result = self.detect(p, ref, folder / "decision.json")
        initial = result["verdict"]
        final = initial
        note = result["reason"]
        output = None
        if initial == REPAIR and self.cfg["auto_repair"]:
            update(self.c, j, state="repairing", verdict=initial, reason=note)
            self.beat("剪辑副本")
            output = folder / "candidate.mp4"
            if not output.exists():
                render(p, output, result["parts"], result["meta"]["fps"])
            update(self.c, j, state="checking")
            review = self.detect(output, ref, folder / "recheck.json", recheck=True)
            ok, explanation = cleared(result, review)
            final = PASS if ok else FAIL
            note += "。剪后复检" + final + "，" + explanation
        if stamp(p) != r["stamp"] or ref_for(p) != ref or (ref and sha(ref) != refsum):
            raise ValueError("源文件或商品图已变更，请重新检测")
        dump(
            folder / "result.json",
            {
                "version": VERSION,
                "seconds": round(time.perf_counter() - started, 3),
                "source": str(p),
                "sha": digest,
                "refhash": refsum,
                "initial": initial,
                "final": final,
                "reason": note,
                "accepted": str(output or p) if final == PASS else None,
            },
        )
        update(self.c, j, state="done", verdict=initial, final=final, reason=note)

    def step(self):
        self.cfg = config(self.base)
        self.job = None
        if (self.base / "stop").exists():
            raise Stop()
        if self.cfg["paused"]:
            self.release()
            self.beat("已暂停")
            return
        if time.time() > self.idle:
            existed = self.c.execute(
                "select value from props where key='root'"
            ).fetchone()
            scan(self.c, self.cfg, baseline=not existed)
            self.idle = time.time() + self.cfg["poll"]
        r = self.c.execute(
            "select * from jobs where state='queued' order by id limit 1"
        ).fetchone()
        if not r:
            if self.model and (time.time() - self.used > self.cfg["idle"] or busy()):
                self.release()
            self.beat("监控新视频")
            time.sleep(0.8)
            return
        try:
            self.process(r)
        except Stop:
            raise
        except Exception as e:
            logging.getLogger(__name__).exception("任务失败")
            self.release()
            retry = r["attempt"] < 2 and isinstance(
                e, (OSError, RuntimeError, TimeoutError, sp.SubprocessError)
            )
            update(
                self.c,
                r["id"],
                state="queued" if retry else "error",
                attempt=r["attempt"] + 1,
                error=str(e)[:450],
            )
            if retry:
                time.sleep(4)

    def loop(self):
        recover(self.c)
        try:
            while True:
                try:
                    self.step()
                    if self.cfg["paused"]:
                        time.sleep(2)
                except Stop:
                    break
                except Exception as e:
                    self.release()
                    self.beat(str(e))
                    logging.getLogger(__name__).exception("工作进程")
                    time.sleep(5)
        finally:
            self.release()
            recover(self.c)
            self.job = None
            self.beat("已停止")
            self.c.close()


def main():
    logging.basicConfig(
        filename=HOME / "worker.log", encoding="utf8", level=logging.INFO
    )
    with (HOME / "worker.lock").open("a+b") as f:
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return
        (HOME / "stop").unlink(missing_ok=True)
        stop = threading.Event()
        worker = Worker()
        link = threading.Thread(
            target=run_link, args=(stop, HOME, db, VERSION), daemon=True
        )
        link.start()
        try:
            worker.loop()
        finally:
            stop.set()
            link.join(3)


if __name__ == "__main__":
    main()

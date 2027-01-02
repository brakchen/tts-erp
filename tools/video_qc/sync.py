"""Durable remote job inbox and local result outbox, independent of GPU inference."""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError

from core import BIN, FLAGS, NAMES, dump, gpu, read, sha
from transport import Transport, dpapi


def settings(cfg: dict) -> dict:
    return {
        "minimum": cfg["minimum"],
        "maxJoins": cfg.get("joins", 1),
        "requireReference": cfg.get("require_ref", False),
        "autoRepair": cfg["auto_repair"],
    }


def options(data: dict) -> dict:
    return {
        "minimum": data["minimum"],
        "joins": data["maxJoins"],
        "require_ref": data["requireReference"],
        "auto_repair": data["autoRepair"],
    }


def install(c: sqlite3.Connection) -> None:
    c.executescript("""
    CREATE TABLE IF NOT EXISTS transfer(
      local_id INTEGER PRIMARY KEY, job TEXT NOT NULL, lease TEXT, foreign_job INTEGER NOT NULL,
      state TEXT NOT NULL, scope TEXT NOT NULL, options TEXT NOT NULL, message TEXT,
      UNIQUE(scope,job)
    );
    """)
    names = {x[1] for x in c.execute("pragma table_info(jobs)")}
    if "policy" not in names:
        try:
            c.execute("alter table jobs add column policy text")
        except sqlite3.OperationalError:
            if "policy" not in {x[1] for x in c.execute("pragma table_info(jobs)")}:
                raise
    c.commit()


def result_body(row: sqlite3.Row, version: str) -> tuple[dict, Path, Path]:
    folder = Path(row["dir"])
    report = read(folder / "result.json")
    d = read(folder / "decision.json")
    m = d["meta"]
    fps = m["fps"]
    incident = [
        {"start": a / fps, "end": b / fps, "reason": NAMES.get(k, k)}
        for a, b, k in d["bad"]
    ]
    checked = report["initial"] == "可修复" and report["final"] != "可修复"
    payload = {
        "initial": report["initial"],
        "final": report["final"],
        "rechecked": checked,
        "duration": m["duration"],
        "retained": d["retained"],
        "seconds": report.get("seconds", max(0, row["updated"] - row["created"])),
        "reason": report["reason"][:2000],
        "incidents": incident,
        "sha256": report["sha"],
        "version": report.get("version", version),
        "hasReference": bool(report["refhash"]),
    }
    return (
        payload,
        folder / "decision.jpg",
        folder / "candidate.mp4" if checked else Path(row["path"]),
    )


def mp4(p: Path, folder: Path) -> Path:
    if p.suffix.lower() == ".mp4":
        return p
    out = folder / "delivery.mp4"
    if not out.exists():
        subprocess.run(
            [
                str(BIN / "ffmpeg.exe"),
                "-v",
                "error",
                "-y",
                "-threads",
                "2",
                "-i",
                str(p),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-c:v",
                "libx264",
                "-threads",
                "3",
                "-crf",
                "17",
                "-preset",
                "veryfast",
                "-c:a",
                "aac",
                str(folder / "delivery.part.mp4"),
            ],
            capture_output=True,
            check=True,
            timeout=240,
            creationflags=FLAGS,
        )
        (folder / "delivery.part.mp4").replace(out)
    return out


class Link:
    def __init__(
        self,
        c: sqlite3.Connection,
        conf: dict,
        api: Transport,
        base: Path,
        version: str,
    ):
        self.c = c
        self.base = base
        self.api = api
        self.node = conf["id"]
        self.scope = conf["url"] + "|" + self.node
        self.conf = conf
        self.version = version
        self.gpu_name = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader", "-i", "0"],
            text=True,
            timeout=8,
            creationflags=FLAGS,
        ).strip()

    def post(self, path: str, **data) -> dict:
        return self.api.post(path, dict(data, nodeId=self.node))

    def note(self, message: str) -> None:
        dump(self.base / "connection.json", {"time": time.time(), "message": message})

    def poll(self, status: str, paused: bool) -> None:
        c = self.c
        pending = c.execute(
            "select count(*) from jobs where state not in ('done','error')"
        ).fetchone()[0]
        active = c.execute(
            """select * from transfer where scope=? and state='pending' and foreign_job=1 order by local_id limit 1""",
            (self.scope,),
        ).fetchone()
        params = {"jobId": active["job"], "lease": active["lease"]} if active else {}
        ack = self.post(
            "heartbeat",
            name=self.conf["name"],
            gpu=self.gpu_name,
            freeMiB=gpu()[0],
            pending=pending,
            status=status[:120],
            version=self.version,
            **params,
        )
        if not ack["enabled"]:
            self.note("等待 ERP 管理员启用节点")
            return
        if paused:
            self.note("已暂停领取")
            return
        if active and not ack["renewed"]:
            with c:
                c.execute(
                    "update transfer set state='stale',message='租约已过期，核对服务器状态' where local_id=?",
                    (active["local_id"],),
                )
            active = None
        self.note("已连接 ERP")
        if self.conf.get("push", False):
            with c:
                for x in c.execute(
                    """select * from jobs where id>? and state='done' and policy is not null
                     and not exists(select 1 from transfer where local_id=jobs.id) order by id limit 10""",
                    (self.conf["after"],),
                ).fetchall():
                    c.execute(
                        "insert into transfer values(?,?,null,0,'pending',?,?,null)",
                        (x["id"], uuid.uuid4().hex, self.scope, x["policy"]),
                    )
        r = c.execute(
            """select j.*,t.job,t.lease,t.foreign_job,t.options from jobs j join transfer t on t.local_id=j.id
            where t.scope=? and t.state='pending' and j.state in ('error','done')
            order by t.foreign_job desc,j.id limit 1""",
            (self.scope,),
        ).fetchone()
        if r:
            try:
                self.publish(r)
            except HTTPError as exc:
                if exc.code not in (409, 422):
                    raise
                if exc.code == 409 and not r["foreign_job"]:
                    raise
                self.issue(r, "回传被拒，需核对任务 " + str(exc.code))
            except (ValueError, FileNotFoundError) as exc:
                self.issue(r, "文件校验失败 " + type(exc).__name__)
        if not active and pending == 0 and self.conf.get("pull", True):
            job = self.post("claim")["job"]
            if job:
                self.accept(job)

    @contextmanager
    def transfer_heartbeat(
        self, job: str, lease: str, status: str, *, interval: float = 15
    ) -> Iterator[None]:
        """Renew while blocking media I/O runs. Only the polling thread may access SQLite."""
        pending = self.c.execute(
            "select count(*) from jobs where state not in ('done','error')"
        ).fetchone()[0]
        stop = threading.Event()
        lost = threading.Event()

        def renew() -> None:
            while not stop.wait(interval):
                try:
                    ack = self.post(
                        "heartbeat",
                        jobId=job,
                        lease=lease,
                        name=self.conf["name"],
                        gpu=self.gpu_name,
                        freeMiB=gpu()[0],
                        pending=pending,
                        status=status,
                        version=self.version,
                    )
                    if not ack["enabled"] or not ack["renewed"]:
                        lost.set()
                        return
                except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                    # A transient network error does not prove the lease is lost.
                    # The server will also check ownership before accepting results.
                    continue

        thread = threading.Thread(target=renew, daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()
        if lost.is_set():
            raise RuntimeError("传输期间租约失效，等待重新领取")

    def accept(self, j: dict) -> None:
        if not re.fullmatch("[a-f0-9]{32}", j["jobId"]):
            raise ValueError("非法任务号")
        folder = self.base / "inbox" / j["jobId"]
        folder.mkdir(parents=True, exist_ok=True)
        video = folder / "source.mp4"
        with self.transfer_heartbeat(j["jobId"], j["lease"], "下载质检素材"):
            self.api.download(j["videoUrl"], video, 200 * 1024 * 1024)
            if j.get("referenceUrl"):
                self.api.download(
                    j["referenceUrl"], folder / "source.ref.png", 20 * 1024 * 1024
                )
        c = self.c
        t = time.time()
        x = c.execute(
            "select local_id from transfer where scope=? and job=?",
            (self.scope, j["jobId"]),
        ).fetchone()
        with c:
            if x:
                c.execute(
                    "update transfer set lease=?,state='pending',message=null where local_id=?",
                    (j["lease"], x[0]),
                )
            else:
                st = video.stat()
                policy = json.dumps(j["settings"])
                ident = c.execute(
                    "insert into jobs(path,stamp,state,created,updated,policy) values(?,?,'queued',?,?,?)",
                    (
                        str(video),
                        str(st.st_size) + "-" + str(st.st_mtime_ns),
                        t,
                        t,
                        policy,
                    ),
                ).lastrowid
                c.execute(
                    "insert into transfer values(?,?,?,1,'pending',?,?,null)",
                    (ident, j["jobId"], j["lease"], self.scope, policy),
                )

    def issue(self, r: sqlite3.Row, msg: str) -> None:
        with self.c:
            self.c.execute(
                "update transfer set state='error',message=? where local_id=?",
                (msg, r["id"]),
            )
        self.note(msg)

    def publish(self, r: sqlite3.Row) -> None:
        lease = r["lease"]
        done = False
        if not r["foreign_job"]:
            ticket = self.post(
                "local",
                jobId=r["job"],
                name=Path(r["path"]).name,
                settings=json.loads(r["options"]),
            )
            lease = ticket["lease"]
            done = ticket["state"] == "done"
        url = "jobs/" + r["job"] + "/"
        if r["state"] == "error":
            self.post(
                url + "failure", lease=lease, message="本机处理失败，详情请在节点查看"
            )
        elif not done:
            report, preview, video = result_body(r, self.version)
            urls = self.post(url + "upload", lease=lease, result=report)
            with self.transfer_heartbeat(r["job"], lease, "回传质检结果"):
                self.api.upload(urls["proof"], preview, "image/jpeg")
                if "video" in urls:
                    if not report["rechecked"] and sha(video) != report["sha256"]:
                        raise ValueError("源片已变更")
                    self.api.upload(
                        urls["video"], mp4(video, preview.parent), "video/mp4"
                    )
            self.post(url + "finish", lease=lease, result=report)
        with self.c:
            self.c.execute(
                "update transfer set state='sent',message=null where local_id=?",
                (r["id"],),
            )


def run_link(stop: threading.Event, base: Path, open_db, version: str) -> None:
    c = open_db(base)
    link = None
    identity = None
    try:
        while not stop.is_set():
            delay = 15
            try:
                p = base / "erp.json"
                conf = read(p) if p.exists() else {}
                if conf.get("enabled"):
                    if identity != conf:
                        token = dpapi(
                            bytes.fromhex(conf["protected"]), decode=True
                        ).decode()
                        link = Link(
                            c,
                            conf,
                            Transport(conf["url"], token, conf.get("mediaHost", "")),
                            base,
                            version,
                        )
                        identity = conf
                    cfg = (
                        read(base / "config.json")
                        if (base / "config.json").exists()
                        else {}
                    )
                    status = (
                        read(base / "state.json")["message"]
                        if (base / "state.json").exists()
                        else "启动"
                    )
                    link.poll(status, cfg.get("paused", False))
                else:
                    link = None
                    identity = None
                    delay = 4
            except (
                OSError,
                ValueError,
                RuntimeError,
                KeyError,
                sqlite3.Error,
                subprocess.SubprocessError,
            ) as exc:
                detail = (
                    str(exc.code) if isinstance(exc, HTTPError) else type(exc).__name__
                )
                dump(
                    base / "connection.json",
                    {"time": time.time(), "message": "连接异常，稍后重试 " + detail},
                )
                delay = 20
            stop.wait(delay)
    finally:
        c.close()

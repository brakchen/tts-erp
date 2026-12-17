"""冷启临时 API（uvicorn 子进程）生命周期：env allowlist、端口、就绪与进程组回收（由 tests/support/spu_price_stats_live.py 无损拆分）。"""


from __future__ import annotations

import http.client
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

# 会话 cookie 名以 app 常量为唯一来源（生产与测试同为 tts_erp_session）。
from tests.support._price_stats_live_specs import REPO_ROOT, TEST_FERNET_KEY

# ─── 冷启临时 API（uvicorn 子进程）────────────────────────────────────


# 子进程只拿这份 allowlist 里的进程级变量；其余键一个都不继承。
_ENV_ALLOWLIST = ("PATH", "HOME", "LANG", "LC_ALL", "TZ")


def api_env(db_url: str) -> dict[str, str]:
    """临时 API 的环境：**显式 allowlist** + 只读测试库 + enforce 鉴权。

    `dict(os.environ)` 会把本机 `.env` 的生产凭据（TIKTOK_*、外部前缀…）带进
    子进程（design §8.1 gate 5 第 1 条），所以这里只放必需键：

    - `TTS_ERP_DB_URL` / `TTS_ERP_DB_URL_TEST` 都指向同一个克隆测试库；
    - 固定强制鉴权 + 确定性测试 Fernet key：与生产同形、无真凭据；
    - `TTS_ERP_RATE_LIMIT_PER_MIN` 抬高：一个 module 内要驱动十几次真实页面请求，
      默认 100/min 会把 E2E 变成限流测试（限流本身另有单测）。
    """
    env = {key: os.environ[key] for key in _ENV_ALLOWLIST if key in os.environ}
    env.update(
        {
            "TTS_ERP_DB_URL": db_url,
            "TTS_ERP_DB_URL_TEST": db_url,
            "TTS_ERP_ACCESS_LOG": "0",
            "TTS_ERP_RATE_LIMIT_PER_MIN": "100000",
            "TTS_ERP_SESSION_SECURE": "0",
            "TTS_ERP_FERNET_KEY": TEST_FERNET_KEY,
            "TTS_ERP_TEST_NO_DOTENV": "1",
            "PYTHONUNBUFFERED": "1",
        }
    )
    return env


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def log_tail(path: Path, lines: int = 40) -> str:
    """冷启 API 日志的最后 `lines` 行（失败留证/探活报错共用）。"""
    if not path.exists():
        return "<no log>"
    return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])


def _wait_healthy(port: int, proc: subprocess.Popen[bytes], log_path: Path) -> None:
    """轮询 /healthz（用 http.client：本机回环，不涉及 URL scheme 审计）。"""
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(
                f"临时 API 提前退出 rc={proc.returncode}\n{log_tail(log_path)}"
            )
        with suppress(OSError):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            try:
                conn.request("GET", "/healthz")
                if conn.getresponse().status == 200:
                    return
            finally:
                conn.close()
        # 启动轮询间隔（不是用例同步 sleep）
        time.sleep(0.2)
    raise AssertionError(f"临时 API 60s 内未就绪\n{log_tail(log_path)}")


@dataclass(frozen=True)
class LiveApi:
    """冷启的临时 API：基址 + 日志/证据目录（失败时往这里写留证）。"""

    base: str
    log_path: Path
    evidence_dir: Path


def _stop_process_group(proc: subprocess.Popen[bytes]) -> None:
    """terminate → kill 升级，收掉整个进程组。

    `start_new_session=True` 使 pgid == pid，子进程再 fork 的成员也一并收掉；
    只调 `proc.terminate()` 会漏掉它们。
    """
    if proc.poll() is None:
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:  # pragma: no cover - 收尾尽力而为
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)


@contextmanager
def live_api_server(db_url: str) -> Iterator[LiveApi]:
    """冷启真实 FastAPI（uvicorn 子进程）并返回基址；退出时收掉整个进程组。"""
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    evidence_dir = Path(tempfile.mkdtemp(prefix="tts-erp-price-e2e-"))
    log_path = evidence_dir / "uvicorn.log"
    command = [
        sys.executable,
        "-m",
        "uvicorn",
        "tts_erp_v2.app:build_app",
        "--factory",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--log-level",
        "warning",
    ]
    with log_path.open("wb") as log:
        proc = subprocess.Popen(
            command,
            cwd=REPO_ROOT,
            env=api_env(db_url),
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            _wait_healthy(port, proc, log_path)
            yield LiveApi(base=base, log_path=log_path, evidence_dir=evidence_dir)
        finally:
            _stop_process_group(proc)

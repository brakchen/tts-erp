"""真机验收测试的设备/ADB/HTTP/证书基建（由 tests/e2e/test_device_agent_real_e2e.py 无损拆分而来）。"""


from __future__ import annotations

import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import time
import urllib.request
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


SERIAL = "2d1a8b73"


PROBE_INIT_SCRIPT = r"""
(() => {
  window.__e2eProbe = window.__e2eProbe || {
    maxDecodeQueue: 0, decodeSamples: 0, closes: []
  };
  if (typeof VideoDecoder !== 'undefined' && !VideoDecoder.prototype.__e2eDecodeWrapped) {
    const originalDecode = VideoDecoder.prototype.decode;
    VideoDecoder.prototype.decode = function(chunk) {
      const result = originalDecode.call(this, chunk);
      const probe = window.__e2eProbe;
      if (probe) {
        probe.decodeSamples += 1;
        if (this.decodeQueueSize > probe.maxDecodeQueue) {
          probe.maxDecodeQueue = this.decodeQueueSize;
        }
      }
      return result;
    };
    VideoDecoder.prototype.__e2eDecodeWrapped = true;
  }
  if (typeof WebSocket !== 'undefined' && !WebSocket.prototype.__e2eCloseWrapped) {
    const originalClose = WebSocket.prototype.close;
    WebSocket.prototype.close = function(code, reason) {
      const probe = window.__e2eProbe;
      if (probe) {
        probe.closes.push({
          url: this.url,
          code: code === undefined ? null : code,
          at: Date.now(),
          stack: (new Error()).stack,
        });
      }
      return originalClose.call(this, code, reason);
    };
    WebSocket.prototype.__e2eCloseWrapped = true;
  }
})();
"""


def _require_opt_in() -> None:
    if os.getenv("TTS_E2E_REAL_DEVICE") != "1":
        pytest.skip("set TTS_E2E_REAL_DEVICE=1 to run the real device-agent E2E")
    if not (REPO / "tts_erp_v2/static/frontend/release.json").is_file():
        pytest.skip("frontend release assets missing; run scripts/build_frontend.sh")


def _free_port() -> int:
    with closing(socket.socket()) as s:
        s.bind(("0.0.0.0", 0))
        return int(s.getsockname()[1])


def _windows_path_to_wsl(value: str) -> str:
    return subprocess.check_output(["wslpath", "-u", value], text=True).strip()


def _wsl_path_to_windows(value: Path) -> str:
    return subprocess.check_output(["wslpath", "-w", str(value)], text=True).strip()


def _find_adb() -> str:
    explicit = os.getenv("TTS_E2E_ADB")
    if explicit:
        return explicit
    for candidate in (
        "/mnt/c/Users/chen/AppData/Local/Microsoft/WinGet/Packages/Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe/platform-tools/adb.exe",
        shutil.which("adb.exe") or "",
        shutil.which("adb") or "",
    ):
        if candidate and Path(candidate).exists():
            return candidate
    raise AssertionError("adb not found; set TTS_E2E_ADB")


def _find_go() -> str:
    explicit = os.getenv("TTS_E2E_GO_EXE")
    for candidate in (
        explicit,
        shutil.which("go.exe"),
        "/mnt/c/Users/chen/tools/go/bin/go.exe",
    ):
        if candidate and Path(candidate).exists():
            return candidate
    out = subprocess.run(
        ["cmd.exe", "/c", "where", "go"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    if out:
        return out.splitlines()[0].strip()
    raise AssertionError("Windows go.exe not found; set TTS_E2E_GO_EXE")


def _find_browser() -> str:
    explicit = os.getenv("TTS_E2E_BROWSER")
    if explicit and Path(explicit).exists():
        return explicit
    roots = sorted(Path.home().glob(".cache/ms-playwright/chromium-*/chrome-linux64/chrome"))
    if roots:
        return str(roots[-1])
    raise AssertionError("Playwright Chromium not found; set TTS_E2E_BROWSER")


def _wsl_ip() -> str:
    raw = subprocess.check_output(["hostname", "-I"], text=True).split()
    addresses = [item for item in raw if ":" not in item]
    if not addresses:
        raise AssertionError("no IPv4 address for WSL instance")
    return addresses[0]


def _generate_certificates(work: Path, ip: str) -> tuple[str, str]:
    ca_key = work / "ca.key"
    ca_crt = work / "ca.crt"
    srv_key = work / "server.key"
    srv_csr = work / "server.csr"
    srv_crt = work / "server.crt"
    ext = work / "ext.cnf"
    ext.write_text(
        "basicConstraints=CA:FALSE\n"
        "keyUsage=digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\n"
        f"subjectAltName=DNS:localhost,IP:127.0.0.1,IP:{ip}\n",
        encoding="ascii",
    )
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
         "-keyout", str(ca_key), "-out", str(ca_crt), "-days", "2",
         "-subj", "/CN=TTS E2E Local CA"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["openssl", "req", "-newkey", "rsa:2048", "-nodes",
         "-keyout", str(srv_key), "-out", str(srv_csr),
         "-subj", "/CN=localhost"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["openssl", "x509", "-req", "-in", str(srv_csr), "-CA", str(ca_crt),
         "-CAkey", str(ca_key), "-CAcreateserial", "-out", str(srv_crt),
         "-days", "2", "-extfile", str(ext)],
        check=True, capture_output=True,
    )
    return str(srv_crt), str(srv_key)


class Adb:
    def __init__(self, exe: str) -> None:
        self.exe = exe
        self.baseline_scids: set[str] = set()

    def run(self, *args: str, timeout: float = 15, check: bool = True) -> str:
        command = [self.exe, "-s", SERIAL, *args]
        completed = None
        for attempt in range(3):
            completed = subprocess.run(
                command, check=False, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=timeout,
            )
            if completed.returncode == 0:
                break
            stderr = completed.stderr
            if "UtilAcceptVsock" not in stderr and "WSL (" not in stderr:
                break
            if attempt < 2:
                time.sleep(0.5)
        assert completed is not None
        if check and completed.returncode != 0:
            raise AssertionError(
                f"adb {' '.join(args)} failed rc={completed.returncode}: "
                f"{completed.stdout[-500:]} {completed.stderr[-500:]}"
            )
        return completed.stdout.replace("\r\n", "\n").strip()

    def shell(self, command: str, timeout: float = 15) -> str:
        return self.run("shell", command, timeout=timeout)

    def dump_ui(self, attempts: int = 20) -> ET.Element:
        last = ""
        for _ in range(attempts):
            out = self.shell(
                "su -c 'rm -f /data/local/tmp/tts-e2e-ui.xml; "
                "uiautomator dump --compressed /data/local/tmp/tts-e2e-ui.xml 2>&1; "
                "cat /data/local/tmp/tts-e2e-ui.xml 2>/dev/null; true'"
            )
            start = out.find("<?xml")
            if start >= 0:
                xml = out[start:]
                end = xml.rfind("</hierarchy>")
                if end >= 0:
                    try:
                        return ET.fromstring(xml[: end + len("</hierarchy>")])
                    except ET.ParseError as exc:
                        last = str(exc)
            last = out[-300:]
            time.sleep(0.25)
        raise AssertionError(f"uiautomator dump failed: {last}")

    def focus(self) -> str:
        return self.shell("dumpsys window windows | grep -E 'mCurrentFocus' || true")

    def wake_home(self) -> None:
        self.shell("su -c 'input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard; input keyevent KEYCODE_HOME'")

    def launch_settings(self) -> None:
        self.wake_home()
        self.shell("am force-stop com.android.settings")
        self.shell("am start -n com.android.settings/.Settings")
        deadline = time.monotonic() + 30
        stable_since = 0.0
        while time.monotonic() < deadline:
            focus = self.focus()
            if "com.android.settings" in focus and "MiuiSettings" in focus:
                stable_since = stable_since or time.monotonic()
                if time.monotonic() - stable_since >= 1.2:
                    return
            else:
                stable_since = 0.0
            time.sleep(0.3)
        raise AssertionError(f"Settings did not open: {self.focus()}")

    def scrcpy_processes(self) -> list[dict[str, str]]:
        out = self.shell(
            "ps -A -o PID,STAT,ARGS 2>/dev/null | grep com.genymobile.scrcpy.Server || true"
        )
        rows = []
        for line in out.splitlines():
            line = line.strip()
            if not line or "grep " in line:
                continue
            match = re.match(r"(\d+)\s+(\S+)\s+(.*)", line)
            if not match:
                continue
            state = match.group(2)
            if state.startswith("Z"):
                continue
            args = match.group(3)
            if not args.startswith("app_process / com.genymobile.scrcpy.Server"):
                continue
            jar = re.search(r"/data/local/tmp/tts-([0-9a-f]{8})\.jar", args)
            scid_match = re.search(r"scid=([0-9a-f]+)", args)
            scid = scid_match.group(1) if scid_match else ""
            preexisting = scid in self.baseline_scids
            rows.append(
                {
                    "pid": match.group(1),
                    "state": state,
                    "args": args,
                    "session_jar": bool(scid) and not preexisting,
                    "preexisting": preexisting,
                    "jar_id": jar.group(1) if jar else (scid[:8] if scid else ""),
                    "scid": scid,
                }
            )
        return rows

    def scrcpy_sockets(self) -> list[str]:
        out = self.shell("grep scrcpy /proc/net/unix || true")
        return sorted({m.group(0) for m in re.finditer(r"@scrcpy_[0-9a-f]+", out)})


def _http_json(url: str, method: str = "GET", timeout: float = 10) -> tuple[int, dict]:
    context = ssl._create_unverified_context()
    request = urllib.request.Request(url, method=method)
    if method == "POST":
        request.data = b""
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            raw = response.read().decode()
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"raw": raw}


def _wait_http(url: str, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            status, _ = _http_json(url, timeout=2)
            if status == 200:
                return
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(0.3)
    raise AssertionError(f"server did not become ready at {url}: {last}")


class Steps:
    def __init__(self) -> None:
        self.results: list[dict] = []

    def run(self, name: str, fn):
        started = time.monotonic()
        try:
            detail = fn()
            self.results.append(
                {"name": name, "ok": True, "detail": detail,
                 "seconds": round(time.monotonic() - started, 2)}
            )
            print(f"E2E_STEP PASS {name}: {json.dumps(detail, ensure_ascii=False)}", flush=True)
            return detail
        except Exception as exc:  # noqa: BLE001
            self.results.append(
                {"name": name, "ok": False, "error": f"{type(exc).__name__}: {exc}",
                 "seconds": round(time.monotonic() - started, 2)}
            )
            print(f"E2E_STEP FAIL {name}: {type(exc).__name__}: {exc}", flush=True)
            return None

"""Real device-agent remote-control E2E over a real phone, ADB, scrcpy, ASGI and WebCodecs.

Opt-in: requires TTS_E2E_REAL_DEVICE=1, an online Android device, Windows ADB
server on 5037, WSL-native checkout with built frontend assets, and a Windows
build of the Go agent test binary. Run through scripts/test_isolated.sh:

    TTS_E2E_REAL_DEVICE=1 TTS_E2E_ADB=/path/to/adb.exe \\
      PG_DOCKER='' bash scripts/test_isolated.sh e2e tests/e2e/test_device_agent_real_e2e.py

No production services or installed TTS device agent service/pipe are used.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from contextlib import closing, suppress
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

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


def test_real_device_agent_remote_control(db_engine) -> None:
    _require_opt_in()
    adb_exe = _find_adb()
    adb = Adb(adb_exe)
    adb.baseline_scids = {
        p["scid"] for p in adb.scrcpy_processes() if p.get("scid")
    }
    devices = adb.run("devices")
    assert re.search(rf"{SERIAL}\s+device", devices), f"device {SERIAL} not online: {devices}"

    steps = Steps()
    report_path = Path(os.getenv("TTS_E2E_REPORT", "/tmp/tts-device-agent-real-e2e-report.json"))
    report: dict = {"serial": SERIAL, "steps": steps.results}

    # Isolated DB setup: TEST_ shop and a real cookie admin account.
    suffix = secrets.token_hex(4)
    username = f"test_e2e_{suffix}"
    password = "TtsE2ePass1"
    shop_id = f"TEST_E2E_SHOP_{suffix}"
    display_name = f"TEST_AGENT_{suffix}"
    machine_label = f"TEST_MACHINE_{suffix}"
    with Session(db_engine) as session:
        from tts_erp_v2.accounts import service as accounts

        accounts.seed_builtin_roles(session)
        shop_pk = int(
            session.execute(
                text(
                    "INSERT INTO commerce.shops "
                    "(platform, shop_id, account_name, shop_alias, region, seller_type, status) "
                    "VALUES ('tiktok', :shop_id, :shop_id, :shop_id, 'VN', 'CROSS_BORDER', 'active') "
                    "RETURNING id"
                ),
                {"shop_id": shop_id},
            ).scalar_one()
        )
        # Authorize the TEST_ tiktok shop through its app credential chain.
        service_id = f"TEST_SVC_{suffix}"
        credential_id = int(
            session.execute(
                text(
                    "INSERT INTO integration.credentials "
                    "(provider, external_account_id, account_label, ciphertext, extra, service_id) "
                    "VALUES ('tiktok', :shop_id, :shop_id, :cipher, '{}'::jsonb, :service_id) "
                    "RETURNING id"
                ),
                {
                    "shop_id": shop_id,
                    "cipher": b"TEST_e2e_ciphertext",
                    "service_id": service_id,
                },
            ).scalar_one()
        )
        session.execute(
            text(
                "INSERT INTO integration.tiktok_app_credentials "
                "(service_id, app_key, app_secret_ciphertext, shop_pk, revision) "
                "VALUES (:service_id, 'TEST_APP_KEY', :secret, :shop_pk, 1)"
            ),
            {
                "service_id": service_id,
                "secret": b"TEST_e2e_secret",
                "shop_pk": shop_pk,
            },
        )
        session.execute(
            text(
                "UPDATE commerce.shops SET credential_id = :credential_id, service_id = :service_id "
                "WHERE id = :shop_pk"
            ),
            {
                "credential_id": credential_id,
                "service_id": service_id,
                "shop_pk": shop_pk,
            },
        )
        accounts.create_user(
            session,
            username=username,
            display_name="TEST E2E Admin",
            password=password,
            roles=["admin"],
            actor="TEST_e2e",
        )
        session.commit()
    report["shopPk"] = shop_pk
    report["username"] = username

    win_temp = _windows_path_to_wsl(
        subprocess.check_output(["cmd.exe", "/c", "echo", "%TEMP%"], text=True).strip()
    )
    work = Path(win_temp) / f"tts-device-agent-e2e-{suffix}"
    work.mkdir(parents=True, exist_ok=True)
    print(f"E2E_WORK {work}", flush=True)

    server = None
    agent = None
    pw = None
    browser = None
    stop_file = None
    adb_offline_file = None
    agent_log = None
    server_log = None
    websockets: list[dict] = []
    requests_seen: list[tuple[str, str, int]] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    try:
        wsl_ip = _wsl_ip()
        cert, key = _generate_certificates(work, wsl_ip)
        port = _free_port()
        base_url = f"https://{wsl_ip}:{port}"
        gateway_url = f"wss://{wsl_ip}:{port}/v2/device-agents/viewer"
        origin = base_url
        report["baseUrl"] = base_url

        # Build the Windows Go agent with a private state dir and assets.
        agent_dir = work / "agent"
        agent_dir.mkdir(parents=True, exist_ok=True)
        exe_win = _wsl_path_to_windows(agent_dir / "e2eagent.exe")
        override = os.getenv("TTS_E2E_AGENT_EXE")
        if override:
            shutil.copy2(override, agent_dir / "e2eagent.exe")
        else:
            go_source = Path(
                os.getenv("TTS_E2E_GO_SOURCE")
                or "/mnt/e/tts-erp/.worktrees/device-agent-root-control/tools/device_bridge"
            )
            subprocess.run(
                [_find_go(), "test", "-c", "./internal/agent", "-o", exe_win],
                cwd=go_source, check=True, capture_output=True, text=True,
            )
        asset = os.getenv("TTS_E2E_SCRCPY_ASSET") or str(
            REPO / "tools/device_bridge/assets/scrcpy-server-v3.3.3"
        )
        assets_dir = agent_dir / "assets"
        assets_dir.mkdir(exist_ok=True)
        shutil.copy2(asset, assets_dir / "scrcpy-server-v3.3.3")
        report["agentExeSha256"] = subprocess.check_output(
            ["sha256sum", str(agent_dir / "e2eagent.exe")], text=True
        ).split()[0]

        env = os.environ.copy()
        env.pop("TTS_ERP_DEVICE_BRIDGE_URL", None)
        env.pop("TTS_ERP_DEVICE_BRIDGE_SECRET", None)
        env.update(
            {
                "TTS_ERP_DB_URL": os.environ["TTS_ERP_DB_URL"],
                "TTS_ERP_DEVICE_AGENTS_ENABLED": "1",
                "TTS_ERP_DEVICE_AGENT_ORIGINS": origin,
                "TTS_ERP_DEVICE_AGENT_GATEWAY_URL": gateway_url,
                "TTS_ERP_SESSION_SECURE": "1",
                "TTS_ERP_LOGIN_RATE_LIMIT": "100",
            }
        )
        server_log = work / "server.log"
        server_log_f = server_log.open("w", encoding="utf-8")
        server = subprocess.Popen(
            [
                sys.executable,
                str(REPO / "scripts/probe_device_agent_real_server.py"),
                "--host", "0.0.0.0",
                "--port", str(port),
                "--cert", cert,
                "--key", key,
            ],
            cwd=REPO,
            env=env,
            stdout=server_log_f,
            stderr=subprocess.STDOUT,
        )
        _wait_http(base_url + "/__e2e__/health", timeout=30)
        print(f"E2E_SERVER_UP {base_url}", flush=True)

        from playwright.sync_api import sync_playwright

        pw = sync_playwright().start()
        browser = pw.chromium.launch(
            headless=True,
            executable_path=_find_browser(),
            args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"],
        )
        context = browser.new_context(
            viewport={"width": 1440, "height": 1200},
            ignore_https_errors=True,
        )
        context.add_init_script(PROBE_INIT_SCRIPT)
        page = context.new_page()
        page.set_default_timeout(90000)
        page.set_default_navigation_timeout(90000)
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))

        def on_websocket(ws) -> None:
            info = {
                "url": ws.url,
                "sent_text": [],
                "recv_text": [],
                "metas": [],
                "sent_binary": 0,
                "recv_binary": 0,
            }
            websockets.append(info)

            def sent(payload):
                if isinstance(payload, (bytes, bytearray)):
                    info["sent_binary"] += 1
                else:
                    info["sent_text"].append(str(payload))

            def received(payload):
                if isinstance(payload, (bytes, bytearray)):
                    info["recv_binary"] += 1
                else:
                    text_payload = str(payload)
                    info["recv_text"].append(text_payload)
                    with suppress(Exception):
                        msg = json.loads(text_payload)
                        if isinstance(msg, dict) and msg.get("type") == "meta":
                            info["meta"] = msg
                            info["metas"].append(msg)

            ws.on("framesent", sent)
            ws.on("framereceived", received)
            ws.on("close", lambda _ws: print(f"E2E_WS_CLOSE {ws.url}", flush=True))

        page.on("websocket", on_websocket)
        page.on(
            "response",
            lambda resp: requests_seen.append(
                (resp.request.method, resp.url.split(base_url)[-1], resp.status)
            ),
        )

        def api(path: str, method: str = "GET", body: dict | None = None) -> dict:
            result = page.evaluate(
                """async ({path, method, body}) => {
                    const headers = {'Accept': 'application/json'};
                    if (body) headers['Content-Type'] = 'application/json';
                    if (method !== 'GET' && method !== 'HEAD') headers['X-Requested-With'] = 'tts-erp';
                    const r = await fetch(path, {method, headers, credentials: 'same-origin',
                        body: body ? JSON.stringify(body) : undefined});
                    const text = await r.text();
                    let data;
                    try { data = JSON.parse(text); } catch { data = text; }
                    return {status: r.status, data};
                }""",
                {"path": path, "method": method, "body": body},
            )
            return result

        # 1. Real ERP login through the React login page.
        login_detail = steps.run(
            "erp_login",
            lambda: _login(page, base_url, username, password),
        )
        assert login_detail, "login failed"

        # 2. Real ERP device binding via the devices page form.
        binding_detail = steps.run(
            "device_binding_ui",
            lambda: _create_binding_ui(page, SERIAL, machine_label, shop_id),
        )
        assert binding_detail, "device binding failed"
        binding = api(f"/v2/daily-video/device-bindings?shopPk={shop_pk}")
        assert binding["status"] == 200, binding
        item = next(
            (row for row in binding["data"]["items"] if row["deviceSerial"] == SERIAL),
            None,
        )
        assert item and item["enabled"] and item["rowVersion"] == 1, binding
        report["binding"] = {
            "deviceSerial": item["deviceSerial"],
            "shopPk": item["shopPk"],
            "rowVersion": item["rowVersion"],
            "transportBeforeAgent": item.get("transport"),
        }

        # 3. Issue enrollment from the logged-in admin session.
        enrollment = api(
            "/v2/device-agents/enrollments",
            "POST",
            {
                "requestId": str(uuid.uuid4()),
                "displayName": display_name,
                "shopPks": [shop_pk],
            },
        )
        assert enrollment["status"] == 201, enrollment
        code = enrollment["data"]["code"]
        report["enrollmentId"] = enrollment["data"]["enrollmentId"]

        # 4. Start the real Go agent test binary with isolated state/assets.
        state_dir = agent_dir / "state"
        state_dir.mkdir(exist_ok=True)
        stop_file = agent_dir / "stop"
        adb_offline_file = agent_dir / "adb-offline"
        agent_pid_file = agent_dir / "agent.pid"
        agent_log = work / "agent.log"
        agent_env = os.environ.copy()
        agent_env.update(
            {
                "TTS_REAL_E2E": "1",
                "TTS_E2E_DIR": _wsl_path_to_windows(state_dir),
                "TTS_E2E_BASE": base_url,
                "TTS_E2E_CODE": code,
                "TTS_E2E_CA": _wsl_path_to_windows(Path(cert)),
                "TTS_E2E_STOP": _wsl_path_to_windows(stop_file),
                "TTS_E2E_ADB_PROXY_PORT": "auto",
                "TTS_E2E_ADB_OFFLINE": _wsl_path_to_windows(adb_offline_file),
                "SSL_CERT_FILE": _wsl_path_to_windows(Path(cert)),
                "GODEBUG": "x509sslcertoverrideplatform=1",
                "WSLENV": (
                    "TTS_REAL_E2E:TTS_E2E_DIR:TTS_E2E_BASE:TTS_E2E_CODE:"
                    "TTS_E2E_CA:TTS_E2E_STOP:TTS_E2E_ADB_PROXY_PORT:"
                    "TTS_E2E_ADB_OFFLINE:SSL_CERT_FILE:GODEBUG"
                ),
            }
        )
        agent_log_f = agent_log.open("w", encoding="utf-8")
        agent = subprocess.Popen(
            [str(agent_dir / "e2eagent.exe"), "-test.run=^TestRealE2EAgent$",
             "-test.v", "-test.timeout=10m"],
            env=agent_env,
            stdout=agent_log_f,
            stderr=subprocess.STDOUT,
        )
        agent_pid_file.write_text(str(agent.pid))

        def agent_online():
            deadline = time.monotonic() + 45
            agent_id = ""
            last = None
            while time.monotonic() < deadline:
                if agent.poll() is not None:
                    raise AssertionError(
                        f"agent exited rc={agent.returncode}: {agent_log.read_text(errors='replace')[-1500:]}"
                    )
                hosts = api("/v2/device-agents?limit=100")
                if hosts["status"] == 200:
                    host = next(
                        (h for h in hosts["data"]["items"] if h["displayName"] == display_name),
                        None,
                    )
                    if host:
                        agent_id = host["agentId"]
                        detail = api(f"/v2/device-agents/{agent_id}")
                        last = detail
                        data = detail.get("data") if isinstance(detail.get("data"), dict) else {}
                        phone = next(
                            (d for d in data.get("devices", []) if d.get("deviceSerial") == SERIAL),
                            None,
                        )
                        if (
                            data.get("hostOnline")
                            and data.get("gatewayOnline")
                            and data.get("configState") == "applied"
                            and phone
                            and phone.get("present")
                            and phone.get("adbState") == "device"
                            and phone.get("remoteAllowed")
                        ):
                            return agent_id, data
                time.sleep(0.7)
            raise AssertionError(f"agent did not become ready: {last}")

        online = steps.run("agent_enroll_boot_policy_heartbeat", agent_online)
        assert online, "agent did not become online"
        agent_id, agent_detail = online
        report["agentId"] = agent_id
        phone = next(d for d in agent_detail["devices"] if d["deviceSerial"] == SERIAL)
        report["phoneObservation"] = phone

        # 5. Auto reconcile may already assign the route; otherwise approve via ERP API.
        def route_active():
            deadline = time.monotonic() + 4
            latest = None
            while time.monotonic() < deadline:
                fresh = api(f"/v2/device-agents/{agent_id}")
                latest = next(
                    d for d in fresh["data"]["devices"] if d["deviceSerial"] == SERIAL
                )
                if latest.get("routeState") == "active" and latest.get("routeGeneration", 0) >= 1:
                    return latest
                time.sleep(0.3)
            return latest

        current_phone = route_active()
        assert current_phone
        if current_phone.get("routeState") == "active" and current_phone.get("routeGeneration", 0) >= 1:
            report["routeApproved"] = {"auto": True, "route": current_phone}
        else:
            approved = api(
                f"/v2/device-agents/{agent_id}/routes/{SERIAL}",
                "PUT",
                {
                    "requestId": str(uuid.uuid4()),
                    "expectedGeneration": current_phone.get("routeGeneration", 0),
                    "expectedBindingVersion": item["rowVersion"],
                    "reason": "ADMIN_APPROVE",
                },
            )
            if approved["status"] == 409 and approved["data"]["detail"]["code"] == "VERSION_CONFLICT":
                current_phone = route_active()
                report["routeApproved"] = {"autoRace": True, "route": current_phone}
                assert current_phone and current_phone.get("routeState") == "active"
            else:
                assert approved["status"] == 200, approved
                report["routeApproved"] = approved["data"]

        def binding_controllable():
            deadline = time.monotonic() + 30
            last = None
            while time.monotonic() < deadline:
                rows = api(f"/v2/daily-video/device-bindings?shopPk={shop_pk}")
                last = rows
                if rows["status"] == 200:
                    row = next(
                        (r for r in rows["data"]["items"] if r["deviceSerial"] == SERIAL),
                        None,
                    )
                    if row and row.get("canControl") and row.get("transport") == "agent-stream-v1":
                        return {
                            "canControl": row["canControl"],
                            "transport": row["transport"],
                            "online": row.get("online"),
                            "connectionHost": row.get("connectionHost"),
                            "adbState": row.get("adbState"),
                        }
                time.sleep(0.5)
            raise AssertionError(f"binding never became controllable: {last}")

        control_ready = steps.run("binding_can_control", binding_controllable)
        assert control_ready, "binding not controllable"

        # 6. Open the real remote-control dialog from the ERP devices page.
        adb.launch_settings()
        page.reload(wait_until="domcontentloaded")
        _wait_page_ready(page)

        def open_dialog():
            row = page.locator("[role=row]", has_text=SERIAL)
            row.wait_for(state="visible")
            button = row.get_by_role("button", name="远程操控")
            button.wait_for(state="visible")
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if button.is_enabled():
                    break
                page.wait_for_timeout(300)
            assert button.is_enabled(), "远程操控 button disabled"
            # Fill a draft while the dialog is still connecting.
            button.click()
            dialog = page.get_by_role("dialog")
            dialog.wait_for(state="visible")
            manual = dialog.get_by_label("发送文字到手机")
            manual.fill("DRAFT_BEFORE_STREAM")
            manual.press("Enter")
            assert manual.input_value() == "DRAFT_BEFORE_STREAM", "draft cleared before streaming"
            return {"opened": True, "draft": "DRAFT_BEFORE_STREAM"}

        opened = steps.run("open_control_dialog", open_dialog)
        assert opened, "dialog failed to open"
        dialog = page.get_by_role("dialog")

        def wait_streaming(timeout: float = 25) -> dict:
            deadline = time.monotonic() + max(timeout, 30)
            last = None
            while time.monotonic() < deadline:
                if dialog.get_by_text("已连接", exact=True).count():
                    stats = _canvas_stats(page)
                    if stats and stats["non_black_ratio"] > 0.05 and stats["colors"] >= 3:
                        return stats
                last = _canvas_stats(page)
                page.wait_for_timeout(300)
            raise AssertionError(
                f"streaming/first frame not reached: stats={last} "
                f"console={console_errors[-5:]} pageErrors={page_errors[-5:]} "
                f"ws={_ws_summary(websockets)}"
            )

        first = steps.run("webcodecs_non_black_first_frame", wait_streaming)
        assert first, "no non-black first frame"

        viewer_sockets = [w for w in websockets if w["url"].endswith("/v2/device-agents/viewer")]
        assert viewer_sockets, f"no viewer websocket: {websockets}"
        current_ws = viewer_sockets[-1]
        meta = current_ws.get("meta")
        assert meta and re.fullmatch(r"avc1\.[0-9a-f]{6}", meta["codec"]), current_ws
        assert "?" not in current_ws["url"] and "#" not in current_ws["url"]
        assert current_ws["recv_binary"] > 0, current_ws
        session_info = api("/v2/daily-video/device-bindings?shopPk=" + str(shop_pk))
        row_now = next(r for r in session_info["data"]["items"] if r["deviceSerial"] == SERIAL)
        assert row_now.get("resourceState") == "remote", row_now
        report["session"] = {
            "viewerUrl": current_ws["url"],
            "meta": meta,
            "recvBinaryFrames": current_ws["recv_binary"],
            "sentTextFrames": len(current_ws["sent_text"]),
            "firstFrame": first,
            "resourceState": row_now.get("resourceState"),
        }

        # Draft survives until streaming.
        draft_now = dialog.get_by_label("发送文字到手机").input_value()
        assert draft_now == "DRAFT_BEFORE_STREAM", draft_now
        dialog.get_by_label("发送文字到手机").fill("")
        report["draftBeforeStreamPreserved"] = draft_now

        # 7. Touch: click the settings search bar using normalized pointer coords.
        def touch_search():
            last = ""
            attempts = 0
            u = v = x = y = 0.0
            deadline = time.monotonic() + 90
            edit = None
            while time.monotonic() < deadline:
                try:
                    adb.launch_settings()
                    ui = adb.dump_ui(attempts=10)
                    edit = _focused_edit(ui)
                    if edit is not None:
                        break
                    node = _find_search_bar(ui)
                    if node is None:
                        last = "search bar missing from UI dump"
                        continue
                    x1, y1, x2, y2 = _bounds(node)
                    width, height = 1080, 1920
                    u = ((x1 + x2) / 2) / width
                    v = ((y1 + y2) / 2) / height
                    x, y = _canvas_viewport_point(page, meta["width"], meta["height"], u, v)
                    page.mouse.click(x, y)
                    attempts += 1
                    wait_until = time.monotonic() + 4
                    while time.monotonic() < wait_until:
                        ui2 = adb.dump_ui(attempts=4)
                        edit = _focused_edit(ui2)
                        if edit is not None:
                            break
                        last = adb.focus()
                        time.sleep(0.3)
                    if edit is not None:
                        break
                except AssertionError as exc:
                    last = str(exc)
                    time.sleep(0.4)
            if edit is None:
                raise AssertionError(f"tap did not focus settings search input: {last}")
            return {
                "normalized": [round(u, 4), round(v, 4)],
                "viewportPoint": [round(x, 1), round(y, 1)],
                "clickAttempts": attempts,
                "editClass": edit.get("class"),
                "editFocused": edit.get("focused"),
                "windowFocus": adb.focus(),
            }

        touch_detail = steps.run("mouse_touch_search", touch_search)
        assert touch_detail, "touch failed"
        report["touch"] = touch_detail
        # Opening Settings search can create a large frame burst; wait for any
        # decoder-backpressure reconnect to settle before sending keys.
        wait_streaming(timeout=20)
        page.wait_for_timeout(1500)
        wait_streaming(timeout=10)
        current_ws = [
            w for w in websockets if w["url"].endswith("/v2/device-agents/viewer")
        ][-1]

        # 8. Physical keyboard input + ordering (text, backspace, more text).
        def keyboard_input():
            wait_streaming(timeout=10)
            # The pointer click focused the hidden input inside the viewport.
            focused = page.evaluate(
                "() => document.activeElement && document.activeElement.getAttribute('aria-label')"
            )
            assert focused == "手机键盘输入", f"unexpected active element: {focused}"
            page.keyboard.type("TTSabc", delay=120)
            _wait_edit_text(adb, "TTSabc")
            page.keyboard.press("Backspace")
            page.keyboard.type("123", delay=120)
            _wait_edit_text(adb, "TTSab123")
            return {"afterType": "TTSabc", "afterBackspaceAndType": "TTSab123"}

        keyboard_detail = steps.run("physical_keyboard_and_order", keyboard_input)
        assert keyboard_detail, "physical keyboard failed"

        # 9. Manual text send box.
        def manual_text():
            box = dialog.get_by_label("发送文字到手机")
            box.fill("OK123")
            dialog.get_by_role("button", name="发送文字").click()
            _wait_edit_text(adb, "TTSab123OK123")
            return {"sent": "OK123", "phoneText": "TTSab123OK123"}

        manual_detail = steps.run("manual_text_send", manual_text)
        assert manual_detail, "manual text failed"

        # 10. Back / Home / Recent toolbar buttons.
        def assert_streaming():
            try:
                wait_streaming(timeout=12)
            except AssertionError as exc:
                raise AssertionError(
                    "dialog left streaming before key: "
                    + dialog.inner_text().replace("\n", " | ")[:800]
                    + f" ws={_ws_summary(websockets)}"
                ) from exc

        def test_home():
            adb.launch_settings()
            assert_streaming()
            dialog.get_by_role("button", name="主页").click()
            _wait_focus_contains(adb, "com.miui.home", timeout=30)
            return {"focus": adb.focus().splitlines()[0]}

        def test_back():
            adb.launch_settings()
            assert_streaming()
            dialog.get_by_role("button", name="返回").click()
            _wait_focus_contains(adb, "com.miui.home", timeout=30)
            return {"focus": adb.focus().splitlines()[0]}

        def test_recent():
            adb.launch_settings()
            assert_streaming()
            dialog.get_by_role("button", name="最近任务").click()
            _wait_focus_contains(adb, "RecentsActivity", timeout=30)
            return {"focus": adb.focus().splitlines()[0]}

        report["key_home"] = steps.run("key_home", test_home)
        report["key_back"] = steps.run("key_back", test_back)
        report["key_recent"] = steps.run("key_recent", test_recent)
        assert report["key_home"] and report["key_back"] and report["key_recent"], "toolbar keys failed"

        # 11. Static screen: no new frames for >15s must keep the session alive.
        def static_screen():
            adb.launch_settings()
            wait_streaming(timeout=10)
            latest = [
                w for w in websockets if w["url"].endswith("/v2/device-agents/viewer")
            ][-1]
            before_ws = len([w for w in websockets if w["url"].endswith("/v2/device-agents/viewer")])
            before_binary = latest["recv_binary"]
            started = time.monotonic()
            page.wait_for_timeout(24_000)
            elapsed = time.monotonic() - started
            assert dialog.get_by_text("已连接", exact=True).count(), "phase left streaming"
            stats = _canvas_stats(page)
            assert stats and stats["non_black_ratio"] > 0.05, stats
            health_status, health = _http_json(base_url + "/__e2e__/health")
            assert health_status == 200 and health["streams"] == 1, health
            after_ws = len([w for w in websockets if w["url"].endswith("/v2/device-agents/viewer")])
            return {
                "waitedSeconds": round(elapsed, 1),
                "viewerSocketsBefore": before_ws,
                "viewerSocketsAfter": after_ws,
                "recvBinaryBefore": before_binary,
                "recvBinaryAfter": latest["recv_binary"],
                "health": health,
                "canvas": stats,
            }

        report["static_screen"] = steps.run("static_screen_24s", static_screen)
        assert report["static_screen"], "static screen failed"

        # 12. Reconnect: force viewer close (1001 gap path), refresh ticket, resume.
        def reconnect():
            wait_streaming(timeout=10)
            before_sockets = len([w for w in websockets if w["url"].endswith("/v2/device-agents/viewer")])
            before_tokens = sum(
                1 for _m, path, _s in requests_seen if path.endswith("/token")
            )
            before_procs = {p["scid"] for p in adb.scrcpy_processes() if p["session_jar"]}
            draft = dialog.get_by_label("发送文字到手机")
            draft.fill("RECONNECT_DRAFT")
            status_code, body = _http_json(base_url + "/__e2e__/viewers/drop", method="POST")
            assert status_code == 200 and body.get("dropped", 0) >= 1, (status_code, body)
            # Press Enter while reconnecting (buttons disabled / phase not streaming);
            # draft must not clear or send early.
            dropped_at = time.monotonic()
            saw_reconnecting = False
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                back_disabled = not dialog.get_by_role("button", name="返回").is_enabled()
                if back_disabled or page.get_by_text("连接中断，正在重连…").count():
                    saw_reconnecting = True
                    draft.press("Enter")
                    page.wait_for_timeout(100)
                    assert draft.input_value() == "RECONNECT_DRAFT", "draft changed during reconnect"
                    break
                page.wait_for_timeout(30)
            assert draft.input_value() == "RECONNECT_DRAFT", "draft lost during reconnect"
            stats = wait_streaming(timeout=25)
            elapsed = time.monotonic() - dropped_at
            sockets_after = [w for w in websockets if w["url"].endswith("/v2/device-agents/viewer")]
            assert len(sockets_after) > before_sockets, "no new viewer socket after reconnect"
            tokens_after = sum(1 for _m, path, _s in requests_seen if path.endswith("/token"))
            assert tokens_after > before_tokens, "no ticket refresh on reconnect"
            new_ws = sockets_after[-1]
            assert new_ws is not current_ws and new_ws.get("meta"), new_ws
            assert new_ws["recv_binary"] > 0
            cleanup_deadline = time.monotonic() + 10
            after_procs: set[str] = []
            while time.monotonic() < cleanup_deadline:
                after_procs = {
                    p["scid"] for p in adb.scrcpy_processes() if p["session_jar"]
                }
                if (after_procs - before_procs) and not (before_procs & after_procs):
                    break
                time.sleep(0.3)
            assert after_procs - before_procs and not (before_procs & after_procs), (
                before_procs,
                after_procs,
            )
            assert draft.input_value() == "RECONNECT_DRAFT", "draft changed before send"
            draft.fill("")
            return {
                "dropped": body["dropped"],
                "sawReconnectingPhase": saw_reconnecting,
                "elapsedSeconds": round(elapsed, 2),
                "viewerSocketsBefore": before_sockets,
                "viewerSocketsAfter": len(sockets_after),
                "tokenRequestsBefore": before_tokens,
                "tokenRequestsAfter": tokens_after,
                "newMeta": new_ws["meta"],
                "newRecvBinary": new_ws["recv_binary"],
                "canvas": stats,
                "scrcpyScidsBefore": sorted(before_procs),
                "scrcpyScidsAfter": sorted(after_procs),
            }

        report["reconnect"] = steps.run("reconnect_refresh_ticket_resume", reconnect)
        # New viewer stream is current for later assertions.
        if report["reconnect"]:
            current_ws = [w for w in websockets if w["url"].endswith("/v2/device-agents/viewer")][-1]
        assert report["reconnect"], "reconnect failed"

        # Verify input still works after reconnect (Home).
        def post_reconnect_key():
            adb.launch_settings()
            dialog.get_by_role("button", name="主页").click()
            _wait_focus_contains(adb, "com.miui.home", timeout=30)
            return {"focus": adb.focus().splitlines()[0]}

        report["post_reconnect_input"] = steps.run("post_reconnect_input", post_reconnect_key)
        assert report["post_reconnect_input"], "input after reconnect failed"

        # 13. Close dialog: release lease, close viewer, stop scrcpy on phone.
        def close_release():
            procs_before = [p for p in adb.scrcpy_processes() if p["session_jar"]]
            assert procs_before, "expected active scrcpy process before close"
            sockets_before = adb.scrcpy_sockets()
            agent_status_before = json.loads((state_dir / "e2e-status.json").read_text())
            dialog.get_by_role("button", name="关闭").click()
            dialog.wait_for(state="hidden")
            deadline = time.monotonic() + 20
            lease_count = None
            health = None
            last_procs = procs_before
            while time.monotonic() < deadline:
                with Session(db_engine) as session:
                    lease_count = int(
                        session.execute(
                            text(
                                "SELECT count(*) FROM publishing.daily_device_control_leases "
                                "WHERE device_serial = :s"
                            ),
                            {"s": SERIAL},
                        ).scalar_one()
                    )
                _, health = _http_json(base_url + "/__e2e__/health")
                last_procs = [p for p in adb.scrcpy_processes() if p["session_jar"]]
                if lease_count == 0 and health["streams"] == 0 and not last_procs:
                    break
                time.sleep(0.4)
            assert lease_count == 0, f"lease row still exists: {lease_count}"
            assert health and health["streams"] == 0, f"gateway stream still active: {health}"
            assert not last_procs, f"scrcpy process still running: {last_procs}"
            remaining_sockets = adb.scrcpy_sockets()
            scids_before = {p["scid"] for p in procs_before}
            leaked_sockets = [
                s for s in remaining_sockets
                if s.split("_", 1)[1] in scids_before
            ]
            assert not leaked_sockets, f"scrcpy socket still open: {leaked_sockets}"
            # Release API must have been called by the dialog cleanup. Pump the
            # Playwright event loop until the response event is delivered.
            release_calls: list[dict] = []
            release_deadline = time.monotonic() + 5
            while time.monotonic() < release_deadline:
                release_calls = [
                    {"method": m, "path": p, "status": s}
                    for m, p, s in requests_seen
                    if p.endswith("/release")
                ]
                if release_calls:
                    break
                page.wait_for_timeout(100)
            assert release_calls and release_calls[-1]["status"] == 200, (
                f"dialog did not call release endpoint: {release_calls}"
            )
            # Agent channel remains connected after the stream closes.
            page.wait_for_timeout(300)
            agent_status_after = json.loads((state_dir / "e2e-status.json").read_text())
            assert agent_status_after.get("channel") is True, agent_status_after
            return {
                "leaseCount": lease_count,
                "health": health,
                "releaseCalls": release_calls,
                "scrcpyBefore": [
                    {"pid": p["pid"], "jarId": p["jar_id"], "scid": p["scid"]}
                    for p in procs_before
                ],
                "scrcpyAfter": last_procs,
                "sessionSocketsBefore": [s for s in sockets_before if s.split("_", 1)[1] in scids_before],
                "sessionSocketsAfter": leaked_sockets,
                "agentChannelBefore": agent_status_before.get("channel"),
                "agentChannelAfter": agent_status_after.get("channel"),
            }

        report["close_release"] = steps.run("close_release", close_release)
        assert report["close_release"], "close release failed"

        # -------- Extended real E2E scenarios (reusing the same harness) --------

        def reopen_extended():
            nonlocal dialog
            page.reload(wait_until="domcontentloaded")
            _wait_page_ready(page)
            dialog = _open_control_dialog(page)
            stats = wait_streaming(timeout=20)
            ws = _viewer_sockets(websockets)[-1]
            return {
                "meta": ws.get("meta"),
                "canvas": stats,
                "viewerSockets": len(_viewer_sockets(websockets)),
            }

        reopen_detail = steps.run("extended_session_reopen", reopen_extended)
        assert reopen_detail, "could not reopen control dialog for extended scenarios"
        current_ws = _viewer_sockets(websockets)[-1]
        meta = current_ws.get("meta")
        report["extendedReopen"] = reopen_detail

        def unicode_manual_text():
            wait_streaming(timeout=10)
            focus = _focus_settings_search_adb(adb)
            box = dialog.get_by_label("发送文字到手机")
            result: dict = {"focus": focus}
            box.fill("你好中文")
            dialog.get_by_role("button", name="发送文字").click()
            page.wait_for_timeout(1200)
            box.fill("🙂🚀")
            dialog.get_by_role("button", name="发送文字").click()
            page.wait_for_timeout(1200)
            unicode_phone_text = _poll_edit_text(adb, "你好中文🙂🚀", timeout=8)
            result["chinese"] = {
                "sent": "你好中文",
                "phoneText": unicode_phone_text,
                "ok": "你好中文" in unicode_phone_text,
            }
            result["emoji"] = {
                "sent": "🙂🚀",
                "phoneText": unicode_phone_text,
                "ok": "🙂🚀" in unicode_phone_text,
            }
            # ASCII control after Unicode attempts: proves the field/stream still injects.
            box.fill("OK")
            dialog.get_by_role("button", name="发送文字").click()
            actual_ascii = _poll_edit_text(adb, unicode_phone_text + "OK", timeout=20)
            result["asciiControl"] = {
                "sent": "OK",
                "phoneText": actual_ascii,
                "ok": actual_ascii.endswith("OK"),
            }
            result["sentTextMessages"] = _recent_sent_texts(websockets)
            if not (
                result["chinese"]["ok"]
                and result["emoji"]["ok"]
                and result["asciiControl"]["ok"]
            ):
                raise AssertionError(json.dumps(result, ensure_ascii=False))
            return result

        report["unicode_manual_text"] = steps.run(
            "unicode_manual_text", unicode_manual_text
        )

        def unicode_mixed_chunk_order():
            wait_streaming(timeout=10)
            box = dialog.get_by_label("发送文字到手机")
            last_text = _edit_text(adb)
            result: dict = {"initialPhoneText": last_text}

            mixed = "中文ABC🙂123"
            box.fill(mixed)
            dialog.get_by_role("button", name="发送文字").click()
            after_mixed = _poll_edit_text(adb, last_text + mixed, timeout=15)
            result["mixed"] = {
                "sent": mixed,
                "phoneText": after_mixed,
                "ok": after_mixed == last_text + mixed,
            }

            def focus_hidden():
                page.evaluate(
                    "() => { const el = document.querySelector('[aria-label=\"手机键盘输入\"]'); if (el) el.focus(); }"
                )
                focused = page.evaluate(
                    "() => document.activeElement && document.activeElement.getAttribute('aria-label')"
                )
                assert focused == "手机键盘输入", f"hidden input not focused: {focused}"

            # ASCII-inject, clipboard-paste and ASCII-inject back to back.
            focus_hidden()
            page.keyboard.type("A")
            box.fill("中文")
            dialog.get_by_role("button", name="发送文字").click()
            focus_hidden()
            page.keyboard.type("B")
            order_expected = last_text + mixed + "A中文B"
            after_order = _poll_edit_text(adb, order_expected, timeout=20)
            result["order"] = {
                "sequence": ["A", "中文", "B"],
                "phoneText": after_order,
                "ok": after_order == order_expected,
            }

            # 302 codepoints -> frontend splits into 300 + 2 text messages.
            chunked = "中" * 150 + "A" * 150 + "尾🙂"
            box.fill(chunked)
            dialog.get_by_role("button", name="发送文字").click()
            chunk_expected = order_expected + chunked
            after_chunk = _poll_edit_text(adb, chunk_expected, timeout=30)
            result["chunked"] = {
                "codepoints": len(chunked),
                "chunkCodepoints": [300, len(chunked) - 300],
                "phoneText": after_chunk,
                "expectedLength": len(chunk_expected),
                "ok": after_chunk == chunk_expected,
            }
            result["sentTextMessages"] = _recent_sent_texts(websockets, limit=20)
            if not (
                result["mixed"]["ok"]
                and result["order"]["ok"]
                and result["chunked"]["ok"]
            ):
                raise AssertionError(json.dumps(result, ensure_ascii=False))
            return result

        report["unicode_mixed_chunk_order"] = steps.run(
            "unicode_mixed_chunk_order", unicode_mixed_chunk_order
        )

        def compositionend_semantics():
            wait_streaming(timeout=10)
            focus = _focus_settings_search_adb(adb)
            page.evaluate(
                """() => {
                    window.__e2eComposition = [];
                    if (!window.__e2eCompHooked) {
                        window.__e2eCompHooked = true;
                        for (const type of ['compositionstart', 'compositionupdate', 'compositionend']) {
                            document.addEventListener(type, e => {
                                if (window.__e2eComposition) {
                                    window.__e2eComposition.push({type, data: e.data || ''});
                                }
                            }, true);
                        }
                    }
                    const hidden = document.querySelector('[aria-label="手机键盘输入"]');
                    if (hidden) hidden.focus();
                }"""
            )
            focused = page.evaluate(
                "() => document.activeElement && document.activeElement.getAttribute('aria-label')"
            )
            assert focused == "手机键盘输入", f"hidden input not focused: {focused}"
            cdp = context.new_cdp_session(page)
            try:
                cdp.send(
                    "Input.imeSetComposition",
                    {"text": "ni", "selectionStart": 2, "selectionEnd": 2},
                )
                cdp.send(
                    "Input.imeSetComposition",
                    {"text": "你", "selectionStart": 1, "selectionEnd": 1},
                )
                cdp.send("Input.insertText", {"text": "你好"})
                page.wait_for_timeout(250)
            finally:
                cdp.detach()
            events = page.evaluate("() => window.__e2eComposition || []")
            try:
                phone_text = _edit_text(adb)
            except AssertionError as exc:
                phone_text = f"dump_error: {exc}"
            hidden_value = page.evaluate(
                "() => { const el = document.querySelector('[aria-label=\"手机键盘输入\"]'); return el ? el.value : null; }"
            )
            types = [event.get("type") for event in events]
            end_events = [event for event in events if event.get("type") == "compositionend"]
            assert "compositionstart" in types and "compositionupdate" in types, events
            assert end_events and end_events[-1].get("data") == "你好", events
            sent_texts = _recent_sent_texts(websockets, limit=20)
            assert "你好" in sent_texts, {
                "events": events,
                "sentTexts": sent_texts,
            }
            return {
                "focus": focus,
                "events": events,
                "sentTextMessages": sent_texts[-10:],
                "phoneText": phone_text,
                "phoneInjectionOk": phone_text.endswith("你好"),
                "hiddenInputValue": hidden_value,
                "note": "Chromium CDP Input.imeSetComposition/Input.insertText；无真实 OS 输入法；文本经前端 compositionend 发送到 viewer WS，手机侧 Unicode 注入情况见 unicode_manual_text",
            }

        report["compositionend_semantics"] = steps.run(
            "compositionend_semantics", compositionend_semantics
        )

        def rotation_display_version():
            wait_streaming(timeout=10)
            before = _latest_meta(websockets)
            assert before is not None, "no initial meta before rotation"
            sockets_before = len(_viewer_sockets(websockets))
            orig_acc = adb.shell("settings get system accelerometer_rotation").strip()
            orig_user = adb.shell("settings get system user_rotation").strip()

            def wait_adb_orientation(expected: str, timeout: float = 30) -> None:
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    if f"SurfaceOrientation: {expected}" in adb.shell(
                        "dumpsys input | grep -i SurfaceOrientation | head -1"
                    ):
                        return
                    time.sleep(0.3)
                raise AssertionError(f"device display orientation did not become {expected}")

            def wait_canvas_dims(width: int, height: int, timeout: float = 15) -> dict:
                deadline = time.monotonic() + timeout
                last = None
                while time.monotonic() < deadline:
                    last = page.evaluate(
                        """() => {
                            const c = document.querySelector('[role="dialog"] canvas');
                            return c ? {width: c.width, height: c.height} : null;
                        }"""
                    )
                    if last and last["width"] == width and last["height"] == height:
                        return last
                    page.wait_for_timeout(250)
                raise AssertionError(f"canvas dims did not become {width}x{height}: {last}")

            metas: list[dict] = []
            try:
                adb.shell("am force-stop com.android.browser")
                adb.shell("am start -W -a android.intent.action.VIEW -d about:blank")
                focus_deadline = time.monotonic() + 10
                while time.monotonic() < focus_deadline:
                    if "com.android.browser" in adb.focus():
                        break
                    page.wait_for_timeout(250)
                else:
                    raise AssertionError(f"browser did not open for rotation: {adb.focus()}")
                time.sleep(0.8)
                adb.shell("settings put system accelerometer_rotation 0")
                adb.shell("settings put system user_rotation 1")
                wait_adb_orientation("1")
                deadline = time.monotonic() + 45
                landscape = None
                next_nudge = 0.0
                while time.monotonic() < deadline:
                    for ws in _viewer_sockets(websockets):
                        for meta in ws.get("metas", []):
                            if (
                                meta["displayVersion"] > before["displayVersion"]
                                and meta["width"] > meta["height"]
                            ):
                                landscape = meta
                    if landscape is not None:
                        break
                    if time.monotonic() >= next_nudge:
                        adb.shell("input swipe 1200 600 500 600 80")
                        next_nudge = time.monotonic() + 2.0
                    page.wait_for_timeout(250)
                assert landscape is not None, (
                    "no landscape meta with higher displayVersion: "
                    f"metas={[m for w in _viewer_sockets(websockets) for m in w.get('metas', [])]}"
                )
                wait_streaming(timeout=15)
                canvas_land = wait_canvas_dims(landscape["width"], landscape["height"])
                stats_land = _canvas_stats(page)
                assert stats_land and stats_land["non_black_ratio"] > 0.05, stats_land
                metas.append(landscape)

                adb.shell("settings put system user_rotation 0")
                wait_adb_orientation("0")
                deadline = time.monotonic() + 45
                portrait = None
                last_meta = None
                next_nudge = 0.0
                while time.monotonic() < deadline:
                    last_meta = _latest_meta(websockets)
                    latest_ws = _viewer_sockets(websockets)[-1]
                    latest_metas = latest_ws.get("metas", [])
                    if (
                        last_meta
                        and last_meta["height"] > last_meta["width"]
                        and latest_metas
                        and (
                            latest_metas[-1]["displayVersion"] > landscape["displayVersion"]
                            or len(_viewer_sockets(websockets)) > sockets_before
                        )
                    ):
                        portrait = last_meta
                        break
                    if time.monotonic() >= next_nudge:
                        adb.shell("input swipe 540 1600 540 500 80")
                        next_nudge = time.monotonic() + 2.0
                    page.wait_for_timeout(250)
                assert portrait is not None, (
                    "no portrait meta after rotation back: "
                    f"latest={last_meta} metas={[m for w in _viewer_sockets(websockets) for m in w.get('metas', [])]}"
                )
                wait_streaming(timeout=15)
                canvas_port = wait_canvas_dims(portrait["width"], portrait["height"])
                stats_port = _canvas_stats(page)
                assert stats_port and stats_port["non_black_ratio"] > 0.05, stats_port
                metas.append(portrait)
                sockets_after = len(_viewer_sockets(websockets))
                return {
                    "before": before,
                    "landscape": landscape,
                    "portrait": portrait,
                    "canvasLandscape": canvas_land,
                    "canvasPortrait": canvas_port,
                    "metas": metas,
                    "viewerSocketsBefore": sockets_before,
                    "viewerSocketsAfter": sockets_after,
                    "reconnectedDuringRotation": sockets_after > sockets_before,
                    "restoredSettings": {
                        "accelerometer_rotation": orig_acc,
                        "user_rotation": orig_user,
                    },
                }
            finally:
                with suppress(Exception):
                    adb.shell(f"settings put system accelerometer_rotation {orig_acc or '1'}")
                    adb.shell(f"settings put system user_rotation {orig_user or '0'}")
                    adb.shell("input keyevent KEYCODE_HOME")

        report["rotation_display_version"] = steps.run(
            "rotation_display_version", rotation_display_version
        )

        def close_extended_session():
            return _close_dialog_verified(dialog, adb, db_engine, base_url)

        report["extended_session_close"] = steps.run(
            "extended_session_close", close_extended_session
        )
        assert report["extended_session_close"], "extended session close failed"

        def dual_session_force_takeover():
            nonlocal dialog
            b_context = None
            b_websockets: list[dict] = []
            b_requests: list[dict] = []
            b_console: list[str] = []
            try:
                page.reload(wait_until="domcontentloaded")
                _wait_page_ready(page)
                dialog = _open_control_dialog(page)
                wait_streaming(timeout=15)
                lease_before = _lease_row(db_engine)
                assert lease_before is not None
                a_sockets_before = len(_viewer_sockets(websockets))

                b_context = browser.new_context(
                    viewport={"width": 1440, "height": 1200},
                    ignore_https_errors=True,
                )
                b_context.add_init_script(PROBE_INIT_SCRIPT)
                b_page = b_context.new_page()
                b_page.set_default_timeout(90000)
                b_page.set_default_navigation_timeout(90000)
                b_page.on(
                    "console",
                    lambda msg: b_console.append(msg.text) if msg.type == "error" else None,
                )
                b_page.on(
                    "response",
                    lambda resp: b_requests.append(
                        {
                            "method": resp.request.method,
                            "path": resp.url.split(base_url)[-1],
                            "status": resp.status,
                        }
                    ),
                )

                def on_b_ws(ws) -> None:
                    info = {"url": ws.url, "meta": None, "recv_binary": 0, "sent_text": 0}
                    b_websockets.append(info)
                    ws.on(
                        "framereceived",
                        lambda payload: _record_ws_frame(info, payload, "recv"),
                    )
                    ws.on(
                        "framesent",
                        lambda payload: _record_ws_frame(info, payload, "sent"),
                    )

                b_page.on("websocket", on_b_ws)
                login_b = _login(b_page, base_url, username, password)
                dialog_b = _open_control_dialog(b_page)
                dialog_b.get_by_text("设备正在被另一个会话操控").wait_for(
                    state="visible", timeout=90000
                )
                occupied_status = [
                    r["status"]
                    for r in b_requests
                    if r["method"] == "POST"
                    and r["path"].endswith("/v2/daily-video/device-control/session")
                ]
                dialog_b.get_by_role("button", name="强行抢占").click()
                deadline = time.monotonic() + 90
                b_stats = None
                while time.monotonic() < deadline:
                    if dialog_b.get_by_text("已连接", exact=True).count():
                        stats = _canvas_stats(b_page)
                        if stats and stats["non_black_ratio"] > 0.05 and stats["colors"] >= 3:
                            b_stats = stats
                            break
                    b_page.wait_for_timeout(250)
                assert b_stats, f"B did not reach non-black stream: {b_console[-5:]}"

                page.get_by_text("设备已被其他会话接管").first.wait_for(
                    state="visible", timeout=90000
                )
                a_error_text = dialog.inner_text().replace("\n", " | ")[:600]
                page.wait_for_timeout(1200)
                a_sockets_after = len(_viewer_sockets(websockets))
                assert a_sockets_after == a_sockets_before, (
                    a_sockets_before,
                    a_sockets_after,
                )
                lease_after = _lease_row(db_engine)
                assert lease_after and lease_after["generation"] > lease_before["generation"], (
                    lease_before,
                    lease_after,
                )
                assert lease_after["sessionId"] != lease_before["sessionId"]

                # Second browser controls the real phone.
                adb.launch_settings()
                dialog_b.get_by_role("button", name="主页").click()
                _wait_focus_contains(adb, "com.miui.home", timeout=30)
                b_home_focus = adb.focus().splitlines()[0]

                dialog_b.get_by_role("button", name="关闭").click()
                dialog_b.wait_for(state="hidden", timeout=30000)
                b_release = [
                    r
                    for r in b_requests
                    if r["path"].endswith("/release")
                ]
                cleanup = _wait_no_control(adb, db_engine, base_url)
                dialog.get_by_role("button", name="关闭").click()
                dialog.wait_for(state="hidden", timeout=30000)
                page.wait_for_timeout(500)
                a_release = [
                    {"method": m, "path": p, "status": s}
                    for m, p, s in requests_seen
                    if p.endswith("/release")
                ][-2:]
                b_viewer = [w for w in b_websockets if w["url"].endswith("/v2/device-agents/viewer")]
                return {
                    "loginB": login_b,
                    "occupiedResponseStatuses": occupied_status,
                    "leaseBefore": lease_before,
                    "leaseAfterForce": lease_after,
                    "aErrorText": a_error_text,
                    "aViewerSocketsBefore": a_sockets_before,
                    "aViewerSocketsAfterPreempt": a_sockets_after,
                    "bCanvas": b_stats,
                    "bViewerSocketCount": len(b_viewer),
                    "bHomeFocus": b_home_focus,
                    "bReleaseRequests": b_release[-2:],
                    "cleanupAfterBClosed": cleanup,
                    "aReleaseTail": a_release,
                }
            finally:
                if b_context is not None:
                    b_context.close()

        report["dual_session_force_takeover"] = steps.run(
            "dual_session_force_takeover", dual_session_force_takeover
        )

        def lease_expiry_4008():
            nonlocal dialog
            page.reload(wait_until="domcontentloaded")
            _wait_page_ready(page)
            dialog = _open_control_dialog(page)
            wait_streaming(timeout=15)
            lease_before = _lease_row(db_engine)
            assert lease_before is not None
            before_sockets = len(_viewer_sockets(websockets))
            with Session(db_engine) as session:
                session.execute(
                    text(
                        "UPDATE publishing.daily_device_control_leases "
                        "SET expires_at = now() + interval '2 seconds', heartbeat_at = now() "
                        "WHERE device_serial = :s"
                    ),
                    {"s": SERIAL},
                )
                session.commit()
            started = time.monotonic()
            page.get_by_text("操控租约已到期").first.wait_for(
                state="visible", timeout=90000
            )
            elapsed = time.monotonic() - started
            page.wait_for_timeout(1500)
            after_sockets = len(_viewer_sockets(websockets))
            assert after_sockets == before_sockets, (before_sockets, after_sockets)
            _, health = _http_json(base_url + "/__e2e__/health")
            assert health.get("streams") == 0, health
            lease_after = _lease_row(db_engine)
            dialog.get_by_role("button", name="关闭").click()
            dialog.wait_for(state="hidden", timeout=30000)
            page.wait_for_timeout(400)
            cleanup = _wait_no_control(adb, db_engine, base_url, timeout=20)
            with Session(db_engine) as session:
                session.execute(
                    text(
                        "DELETE FROM publishing.daily_device_control_leases "
                        "WHERE device_serial = :s"
                    ),
                    {"s": SERIAL},
                )
                session.commit()
            return {
                "leaseBefore": lease_before,
                "leaseAfterExpiry": lease_after,
                "expiryElapsedSeconds": round(elapsed, 2),
                "viewerSocketsBefore": before_sockets,
                "viewerSocketsAfter": after_sockets,
                "health": health,
                "cleanup": cleanup,
                "note": "测试内将隔离库租约缩短到 2s，走真实 monitor/review 4008 停止路径",
            }

        report["lease_expiry_4008"] = steps.run("lease_expiry_4008", lease_expiry_4008)

        def adb_offline_recovery():
            nonlocal dialog
            page.reload(wait_until="domcontentloaded")
            _wait_page_ready(page)
            dialog = _open_control_dialog(page)
            wait_streaming(timeout=15)
            before_sockets = len(_viewer_sockets(websockets))
            _, health_before = _http_json(base_url + "/__e2e__/health")
            adb_offline_file.write_text("1")
            try:
                started = time.monotonic()
                page.get_by_text("设备连接已断开").first.wait_for(
                    state="visible", timeout=90000
                )
                stream_lost_seconds = round(time.monotonic() - started, 2)
                deadline = time.monotonic() + 45
                scan_error = None
                while time.monotonic() < deadline:
                    detail = api(f"/v2/device-agents/{agent_id}")
                    rows = api(f"/v2/daily-video/device-bindings?shopPk={shop_pk}")
                    if detail["status"] == 200 and rows["status"] == 200:
                        data = detail["data"]
                        row = next(
                            r for r in rows["data"]["items"] if r["deviceSerial"] == SERIAL
                        )
                        if data.get("scan") == "error" and not row.get("canControl"):
                            scan_error = {
                                "scan": data.get("scan"),
                                "hostOnline": data.get("hostOnline"),
                                "gatewayOnline": data.get("gatewayOnline"),
                                "canControl": row.get("canControl"),
                                "controlReason": row.get("controlReason"),
                                "online": row.get("online"),
                                "adbState": row.get("adbState"),
                            }
                            break
                    time.sleep(0.4)
                assert scan_error, "ERP did not observe ADB scan error"
                dialog.get_by_role("button", name="关闭").click()
                dialog.wait_for(state="hidden", timeout=30000)
                lost_cleanup = _wait_no_control(adb, db_engine, base_url, timeout=10)
            finally:
                adb_offline_file.unlink(missing_ok=True)
            recovery_started = time.monotonic()
            deadline = time.monotonic() + 90
            recovered = None
            while time.monotonic() < deadline:
                detail = api(f"/v2/device-agents/{agent_id}")
                rows = api(f"/v2/daily-video/device-bindings?shopPk={shop_pk}")
                if detail["status"] == 200 and rows["status"] == 200:
                    data = detail["data"]
                    phone_now = next(
                        (
                            d
                            for d in data.get("devices", [])
                            if d.get("deviceSerial") == SERIAL
                        ),
                        None,
                    )
                    row = next(
                        r for r in rows["data"]["items"] if r["deviceSerial"] == SERIAL
                    )
                    if (
                        data.get("scan") == "ok"
                        and data.get("hostOnline")
                        and data.get("gatewayOnline")
                        and phone_now
                        and phone_now.get("present")
                        and phone_now.get("adbState") == "device"
                        and row.get("canControl")
                    ):
                        recovered = {
                            "scan": data.get("scan"),
                            "hostOnline": data.get("hostOnline"),
                            "gatewayOnline": data.get("gatewayOnline"),
                            "routeState": phone_now.get("routeState"),
                            "controlReason": row.get("controlReason"),
                            "online": row.get("online"),
                            "adbState": row.get("adbState"),
                        }
                        break
                time.sleep(0.4)
            recovery_seconds = round(time.monotonic() - recovery_started, 2)
            assert recovered, "ERP did not recover after ADB restored"
            page.reload(wait_until="domcontentloaded")
            _wait_page_ready(page)
            dialog = _open_control_dialog(page)
            stats = wait_streaming(timeout=20)
            ws = _viewer_sockets(websockets)[-1]
            after_meta = ws.get("meta")
            close_cleanup = _close_dialog_verified(dialog, adb, db_engine, base_url)
            return {
                "healthBefore": health_before,
                "streamLostSeconds": stream_lost_seconds,
                "scanError": scan_error,
                "lostCleanup": lost_cleanup,
                "recoverySeconds": recovery_seconds,
                "recovered": recovered,
                "recontrolMeta": after_meta,
                "recontrolCanvas": stats,
                "recontrolClose": close_cleanup,
                "viewerSocketsBefore": before_sockets,
                "viewerSocketsAfterRecoveryScenario": len(_viewer_sockets(websockets)),
            }

        report["adb_offline_recovery"] = steps.run(
            "adb_offline_recovery", adb_offline_recovery
        )

        def decode_queue_probe():
            nonlocal dialog
            page.reload(wait_until="domcontentloaded")
            _wait_page_ready(page)
            dialog = _open_control_dialog(page)
            wait_streaming(timeout=15)
            page.evaluate(
                """() => {
                    if (window.__e2eProbe) {
                        window.__e2eProbe.maxDecodeQueue = 0;
                        window.__e2eProbe.decodeSamples = 0;
                        window.__e2eProbe.closes = [];
                    }
                }"""
            )
            before_sockets = len(_viewer_sockets(websockets))
            cdp = context.new_cdp_session(page)
            try:
                cdp.send("Emulation.setCPUThrottlingRate", {"rate": 10})
                adb.launch_settings()
                for index in range(20):
                    adb.shell(
                        f"input swipe 540 {1600 - (index % 4) * 180} 540 {420 + (index % 3) * 140} 60"
                    )
                    page.wait_for_timeout(70)
            finally:
                with suppress(Exception):
                    cdp.send("Emulation.setCPUThrottlingRate", {"rate": 1})
                cdp.detach()
            page.wait_for_timeout(1800)
            probe = page.evaluate("() => window.__e2eProbe || null")
            sockets = _viewer_sockets(websockets)
            try:
                wait_streaming(timeout=15)
            except AssertionError:
                pass
            close_cleanup = None
            with suppress(Exception):
                close_cleanup = _close_dialog_verified(
                    dialog, adb, db_engine, base_url
                )
            closes = []
            if probe:
                for item in probe.get("closes", [])[-5:]:
                    closes.append(
                        {
                            "url": item.get("url"),
                            "code": item.get("code"),
                            "stackHead": (item.get("stack") or "")[:700],
                        }
                    )
            return {
                "maxDecodeQueue": (probe or {}).get("maxDecodeQueue"),
                "decodeSamples": (probe or {}).get("decodeSamples"),
                "clientCloses": closes,
                "viewerSocketsBefore": before_sockets,
                "viewerSocketsAfter": len(sockets),
                "reconnectedDuringStress": len(sockets) > before_sockets,
                "closeCleanup": close_cleanup,
                "note": "仅在 WSL headless 软件解码/10x CPU 节流下做观测，不据此改生产代码",
            }

        report["decode_queue_probe"] = steps.run(
            "decode_queue_probe", decode_queue_probe
        )

        report["consoleErrors"] = console_errors[-10:]
        report["pageErrors"] = page_errors[-10:]
        report["allWebsockets"] = _ws_summary(websockets)
        report["requestsTail"] = [
            {"method": m, "path": p, "status": s} for m, p, s in requests_seen[-40:]
        ]
    finally:
        with suppress(Exception):
            if adb_offline_file is not None:
                adb_offline_file.unlink(missing_ok=True)
        with suppress(Exception):
            if stop_file is not None and not stop_file.exists():
                stop_file.write_text("stop")
        with suppress(Exception):
            if agent is not None and agent.poll() is None:
                try:
                    agent.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    agent.terminate()
                    with suppress(Exception):
                        agent.wait(timeout=5)
        with suppress(Exception):
            if browser is not None:
                browser.close()
        with suppress(Exception):
            if pw is not None:
                pw.stop()
        with suppress(Exception):
            if server is not None and server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
        report["steps"] = steps.results
        report["allWebsockets"] = _ws_summary(websockets)
        report["requestsTail"] = [
            {"method": m, "path": p, "status": s} for m, p, s in requests_seen[-80:]
        ]
        report["consoleErrors"] = console_errors[-10:]
        report["pageErrors"] = page_errors[-10:]
        # Capture agent/server tails for failures.
        with suppress(Exception):
            if agent_log is not None and agent_log.exists():
                report["agentLogTail"] = agent_log.read_text(errors="replace")[-12000:]
        with suppress(Exception):
            if server_log is not None and server_log.exists():
                report["serverLogTail"] = server_log.read_text(errors="replace")[-20000:]
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"E2E_REPORT {report_path}", flush=True)
        shutil.rmtree(work, ignore_errors=True)

    failed = [item for item in steps.results if not item["ok"]]
    if failed:
        pytest.fail(
            "real device-agent E2E failures: "
            + "; ".join(f"{item['name']}: {item.get('error')}" for item in failed)
        )


def _login(page, base_url: str, username: str, password: str) -> dict:
    response = page.goto(
        base_url + "/v2/pages/daily-video-devices",
        wait_until="domcontentloaded",
        timeout=90000,
    )
    assert response is not None and response.status in (200, 302), response
    page.wait_for_url(re.compile(r"/v2/auth/login"), timeout=90000)
    form = page.get_by_role("form", name="登录表单")
    form.locator('input[name="username"]').fill(username)
    form.locator('input[name="password"]').fill(password)
    with page.expect_response(
        lambda r: r.url.endswith("/v2/auth/login") and r.request.method == "POST",
        timeout=90000,
    ) as info:
        form.get_by_role("button", name=re.compile(r"^登录")).click()
    status = info.value.status
    assert status == 200, f"login failed: {status}"
    page.wait_for_url(
        lambda url: "/v2/auth/login" not in url
        and "/v2/pages/daily-video-devices" in url,
        timeout=90000,
    )
    _wait_page_ready(page)
    page.get_by_text("设备绑定管理").first.wait_for(state="visible")
    me = page.evaluate(
        "async () => (await fetch('/v2/auth/me', {credentials: 'same-origin'})).json()"
    )
    return {"url": page.url, "title": page.title(), "loginStatus": status, "me": me}


def _wait_page_ready(page) -> None:
    page.locator("#frontend-root main").wait_for(state="visible", timeout=90000)
    with suppress(Exception):
        page.locator("[data-page-skeleton]").wait_for(state="hidden", timeout=30000)


def _create_binding_ui(page, serial: str, machine_label: str, shop_id: str) -> dict:
    _wait_page_ready(page)
    page.get_by_role("button", name="新增绑定").click()
    form = page.get_by_role("form", name="设备绑定表单")
    form.wait_for(state="visible")
    form.locator('input[name="deviceSerial"]').fill(serial)
    # HeroUI Select: open by label, choose the TEST_ shop option.
    form.get_by_label("绑定店铺").click()
    option = page.get_by_role("option", name=re.compile(re.escape(shop_id)))
    option.wait_for(state="visible")
    option.click()
    form.locator('input[name="machineLabel"]').fill(machine_label)
    form.locator('input[name="machineIndex"]').fill("1")
    form.get_by_role("button", name="保存").click()
    form.wait_for(state="hidden", timeout=60000)
    page.locator("[role=row]", has_text=serial).wait_for(state="visible", timeout=60000)
    return {
        "serial": serial,
        "machineLabel": machine_label,
        "shopOption": shop_id,
    }


def _canvas_stats(page) -> dict | None:
    return page.evaluate(
        """() => {
            const dialog = document.querySelector('[role="dialog"]');
            if (!dialog) return null;
            const canvas = dialog.querySelector('canvas');
            if (!canvas || !canvas.width || !canvas.height) return null;
            const ctx = canvas.getContext('2d');
            if (!ctx) return null;
            const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
            let nonBlack = 0, sampled = 0, sum = 0;
            const colors = new Set();
            const step = Math.max(1, Math.floor((data.length / 4) / 4000));
            for (let px = 0; px < data.length / 4; px += step) {
                const i = px * 4;
                const r = data[i], g = data[i + 1], b = data[i + 2];
                const total = r + g + b;
                sum += total;
                if (total > 36) nonBlack += 1;
                if (colors.size < 128) colors.add((r >> 4) << 8 | (g >> 4) << 4 | (b >> 4));
                sampled += 1;
            }
            return {
                width: canvas.width,
                height: canvas.height,
                sampled,
                nonBlack,
                non_black_ratio: sampled ? nonBlack / sampled : 0,
                mean: sampled ? sum / (sampled * 3) : 0,
                colors: colors.size,
            };
        }"""
    )


def _ws_summary(websockets: list[dict]) -> list[dict]:
    return [
        {
            "url": w["url"],
            "meta": w.get("meta"),
            "metas": w.get("metas", []),
            "recvBinary": w["recv_binary"],
            "sentBinary": w["sent_binary"],
            "sentText": len(w["sent_text"]),
            "recvText": len(w["recv_text"]),
        }
        for w in websockets
    ]


def _bounds(node: ET.Element) -> tuple[int, int, int, int]:
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.attrib.get("bounds", ""))
    assert match, node.attrib
    return tuple(int(match.group(i)) for i in range(1, 5))  # type: ignore[return-value]


def _find_search_bar(root: ET.Element) -> ET.Element | None:
    for node in root.iter("node"):
        if node.attrib.get("resource-id") == "android:id/input" and "搜索" in node.attrib.get("text", ""):
            return node
    return None


def _focused_edit(root: ET.Element) -> ET.Element | None:
    for node in root.iter("node"):
        cls = node.attrib.get("class", "")
        if "EditText" in cls:
            return node
    return None


def _edit_text(adb: Adb) -> str:
    root = adb.dump_ui(attempts=4)
    edit = _focused_edit(root)
    if edit is None:
        return ""
    return edit.attrib.get("text", "")


def _wait_edit_text(adb: Adb, expected: str, timeout: float = 60) -> str:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        try:
            last = _edit_text(adb)
        except AssertionError as exc:
            last = str(exc)
            time.sleep(0.4)
            continue
        if last == expected:
            return last
        time.sleep(0.4)
    raise AssertionError(f"EditText text={last!r}, expected={expected!r}")


def _poll_edit_text(adb: Adb, expected: str, timeout: float = 12) -> str:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        try:
            last = _edit_text(adb)
        except AssertionError as exc:
            last = f"dump_error: {exc}"
        if last == expected:
            return last
        time.sleep(0.4)
    return last


def _focus_settings_search_adb(adb: Adb) -> dict:
    adb.launch_settings()
    last = ""
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            ui = adb.dump_ui(attempts=10)
            if _focused_edit(ui) is not None:
                return {"alreadyFocused": True}
            node = _find_search_bar(ui)
            assert node is not None, "Settings search bar not found"
            x1, y1, x2, y2 = _bounds(node)
            cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
            adb.shell(f"input tap {cx} {cy}")
            wait_until = time.monotonic() + 15
            while time.monotonic() < wait_until:
                ui2 = adb.dump_ui(attempts=4)
                edit = _focused_edit(ui2)
                if edit is not None:
                    return {
                        "tap": [cx, cy],
                        "editClass": edit.get("class"),
                        "editFocused": edit.get("focused"),
                    }
                time.sleep(0.3)
        except AssertionError as exc:
            last = str(exc)
        time.sleep(0.3)
    raise AssertionError(f"could not focus settings search via adb: {last}")


def _record_ws_frame(info: dict, payload, direction: str) -> None:
    binary = isinstance(payload, (bytes, bytearray))
    if direction == "recv":
        if binary:
            info["recv_binary"] = int(info.get("recv_binary", 0)) + 1
        else:
            with suppress(Exception):
                msg = json.loads(str(payload))
                if isinstance(msg, dict) and msg.get("type") == "meta":
                    info["meta"] = msg
    elif not binary:
        info["sent_text"] = int(info.get("sent_text", 0)) + 1


def _viewer_sockets(websockets: list[dict]) -> list[dict]:
    return [w for w in websockets if w["url"].endswith("/v2/device-agents/viewer")]


def _latest_meta(websockets: list[dict]) -> dict | None:
    sockets = _viewer_sockets(websockets)
    for item in reversed(sockets):
        if item.get("meta"):
            return item["meta"]
    return None


def _recent_sent_texts(websockets: list[dict], limit: int = 12) -> list[str]:
    values: list[str] = []
    for ws in _viewer_sockets(websockets):
        for payload in ws.get("sent_text", []):
            with suppress(Exception):
                msg = json.loads(payload)
                if isinstance(msg, dict) and msg.get("type") == "text":
                    values.append(str(msg.get("text")))
    return values[-limit:]


def _wait_viewer_meta(websockets: list[dict], predicate, timeout: float = 12) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = _latest_meta(websockets)
        if last is not None and predicate(last):
            return last
        time.sleep(0.25)
    raise AssertionError(f"viewer meta condition not met: last={last}")


def _open_control_dialog(page_obj) -> object:
    row = page_obj.locator("[role=row]", has_text=SERIAL)
    row.wait_for(state="visible", timeout=90000)
    button = row.get_by_role("button", name="远程操控")
    button.wait_for(state="visible", timeout=30000)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if button.is_enabled():
            break
        page_obj.wait_for_timeout(200)
    assert button.is_enabled(), "远程操控 button disabled"
    button.click()
    dialog = page_obj.get_by_role("dialog")
    dialog.wait_for(state="visible", timeout=30000)
    return dialog


def _lease_row(db_engine) -> dict | None:
    with Session(db_engine) as session:
        row = session.execute(
            text(
                "SELECT session_id, generation, expires_at, holder_actor "
                "FROM publishing.daily_device_control_leases WHERE device_serial = :s"
            ),
            {"s": SERIAL},
        ).first()
    if row is None:
        return None
    return {
        "sessionId": str(row[0]),
        "generation": int(row[1]),
        "expiresAt": row[2].isoformat(),
        "holderActor": row[3],
    }


def _wait_no_control(adb: Adb, db_engine, base_url: str, timeout: float = 30) -> dict:
    deadline = time.monotonic() + timeout
    health = None
    lease_count = None
    procs = []
    while time.monotonic() < deadline:
        with Session(db_engine) as session:
            lease_count = int(
                session.execute(
                    text(
                        "SELECT count(*) FROM publishing.daily_device_control_leases "
                        "WHERE device_serial = :s"
                    ),
                    {"s": SERIAL},
                ).scalar_one()
            )
        _, health = _http_json(base_url + "/__e2e__/health")
        procs = [p for p in adb.scrcpy_processes() if p["session_jar"]]
        if lease_count == 0 and health.get("streams") == 0 and not procs:
            return {"leaseCount": lease_count, "health": health, "scrcpy": procs}
        time.sleep(0.3)
    raise AssertionError(
        f"control cleanup not reached: lease={lease_count} health={health} procs={procs}"
    )


def _close_dialog_verified(dialog, adb: Adb, db_engine, base_url: str) -> dict:
    dialog.get_by_role("button", name="关闭").click()
    dialog.wait_for(state="hidden", timeout=30000)
    return _wait_no_control(adb, db_engine, base_url)


def _wait_focus_contains(adb: Adb, needle: str, timeout: float = 30) -> str:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        last = adb.focus()
        if needle in last:
            return last
        time.sleep(0.3)
    raise AssertionError(f"focus did not contain {needle!r}: {last}")


def _canvas_viewport_point(page, width: int, height: int, u: float, v: float) -> tuple[float, float]:
    return page.evaluate(
        """({w, h, u, v}) => {
            const dialog = document.querySelector('[role="dialog"]');
            const canvas = dialog.querySelector('canvas');
            const rect = canvas.getBoundingClientRect();
            const scale = Math.min(rect.width / w, rect.height / h);
            const left = rect.left + (rect.width - w * scale) / 2;
            const top = rect.top + (rect.height - h * scale) / 2;
            return [left + u * w * scale, top + v * h * scale];
        }""",
        {"w": width, "h": height, "u": u, "v": v},
    )

# tts-erp device bridge

Authenticated WebSocket relay between the ERP browser client and the local ADB
Server. The browser uses [Tango](https://github.com/yume-chan/ya-webadb)
(`@yume-chan/adb`, `@yume-chan/adb-scrcpy`, WebCodecs) to list devices, stream
scrcpy video and inject touch/keyboard input. This process only forwards raw
ADB Server bytes; it does not parse ADB or scrcpy packets.

The bridge is a single Go executable. It needs no Node.js runtime and, built
with `-H=windowsgui`, opens no console window.

## Install on Windows (recommended)

The repository installer builds `bridge.exe` when Go is available (or reuses an
existing binary), fetches the pinned scrcpy-server, writes `.env` with a
private ACL and registers a logon scheduled task:

```powershell
$env:TTS_ERP_DEVICE_BRIDGE_SECRET = '<same as ERP>'
pwsh -NoProfile -File scripts/envsetup/install-device-bridge.ps1 -Mode Check
pwsh -NoProfile -File scripts/envsetup/install-device-bridge.ps1 -Mode Apply `
  -AllowedOrigins 'https://chen.daqiangplatform.com'
```

See [每日发布设备：浏览器远程操控](../../docs/video-publish/daily/device-control.md)
for multi-machine deployment, the frp + Nginx public subdomain recipe and
troubleshooting. Sample configs live in `deploy/`.

## Manual quick start

```powershell
cd tools/device_bridge
go build -trimpath -ldflags "-s -w -H=windowsgui" -o bridge.exe .
.\bridge.exe -fetch-server      # downloads scrcpy-server 3.3.3 and verifies SHA-256
cp .env.example .env            # then set DEVICE_BRIDGE_SECRET (same as ERP)
.\bridge.exe -console           # -console mirrors the file log to stderr
```

Default endpoint: `http://127.0.0.1:15038`. Logs go to `bridge.log` next to the
executable; `-console` also writes to stderr for manual debugging.

- `GET /healthz` — liveness.
- `WS /bridge?token=<HMAC token>` — raw ADB Server relay. Tokens carry `sid`/`serial`/`generation` so the bridge can group one browser session's sockets.
- `GET /scrcpy-server?token=<HMAC token>` — pinned scrcpy-server binary.
- `POST /sessions/close` — ERP-only admin call; `Authorization: Bearer <admin HMAC>`; body `{serial, exceptSid}`; closes superseded sockets with code `4001`. The old frontend also detects heartbeat `409`.

The ERP signs the token. See
[每日发布设备：浏览器远程操控](../../docs/video-publish/daily/device-control.md)
for the token contract, HTTPS/WSS entry, security boundary and troubleshooting.

## Tests

```powershell
cd tools/device_bridge
go vet ./...
go test ./...
```

`TTS_TEST_REAL_ADB=1 go test -run TestRealADBRelay` additionally probes the
local ADB Server on `127.0.0.1:5037` (read-only `host:devices`).

## Upstream and licenses

- Relay shape follows Tango Bridge (`tango-adb/bridge-rs`, MIT),
  <https://github.com/tango-adb/bridge-rs>.
- `github.com/gorilla/websocket` 1.5.3 (BSD-2-Clause),
  <https://github.com/gorilla/websocket>.
- `github.com/joho/godotenv` 1.5.1 (MIT),
  <https://github.com/joho/godotenv>.
- scrcpy server 3.3.3: Apache-2.0,
  <https://github.com/Genymobile/scrcpy/releases/tag/v3.3.3>.

## Security

- Keep the listener on `127.0.0.1`; expose it through the frp + Nginx HTTPS
  subdomain (or Tailscale Serve) with an IP/identity gate.
- `DEVICE_BRIDGE_ALLOWED_ORIGINS` must include the exact ERP origin.
- A token grants raw ADB Server access, not just one device. Issue it only to
  admin/readwrite operators and keep the bridge on a private network.
- The admin close token uses the same secret with `aud=tts-erp-device-bridge-admin`
  and `scope=close-session`; it is short-lived and best-effort.
- Do not log `?token=`. The bridge itself logs neither the token nor request
  bodies.

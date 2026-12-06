# tts-erp device bridge

Authenticated WebSocket relay between the ERP browser client and the local ADB
Server. The browser uses [Tango](https://github.com/yume-chan/ya-webadb)
(`@yume-chan/adb`, `@yume-chan/adb-scrcpy`, WebCodecs) to list devices, stream
scrcpy video and inject touch/keyboard input. This process only forwards raw
ADB Server bytes; it does not parse ADB or scrcpy packets.

## Install on Windows (recommended)

The repository installer handles dependencies, scrcpy-server, `.env` ACL and a
logon scheduled task. The task launches node through
`scripts/hidden-launch.vbs` (window style 0), so logging in does not open a
terminal window; the launcher waits for node and propagates its exit code, so
Task Scheduler's restart-on-failure still applies.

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

```bash
cp .env.example .env
# Set DEVICE_BRIDGE_SECRET to the same value as ERP TTS_ERP_DEVICE_BRIDGE_SECRET.
npm install
npm run fetch-server    # downloads scrcpy-server 3.3.3 and verifies SHA-256
npm start
```

Default endpoint: `http://127.0.0.1:15038`.

- `GET /healthz` — liveness.
- `WS /bridge?token=<HMAC token>` — raw ADB Server relay. Tokens carry `sid`/`serial`/`generation` so the bridge can group one browser session's sockets.
- `GET /scrcpy-server?token=<HMAC token>` — pinned scrcpy-server binary.
- `POST /sessions/close` — ERP-only admin call; `Authorization: Bearer <admin HMAC>`; body `{serial, exceptSid}`; closes superseded sockets with code `4001`. The old frontend also detects heartbeat `409`.

The ERP signs the token. See
[每日发布设备：浏览器远程操控](../../docs/video-publish/daily/device-control.md)
for the token contract, HTTPS/WSS entry, security boundary and troubleshooting.

## Upstream and licenses

- Tango / ya-webadb (`@yume-chan/adb` 2.6.4, `@yume-chan/adb-scrcpy` 2.3.2,
  `@yume-chan/scrcpy` 2.3.0, `@yume-chan/scrcpy-decoder-webcodecs` 2.5.3):
  MIT, <https://github.com/yume-chan/ya-webadb>.
- scrcpy server 3.3.3: Apache-2.0,
  <https://github.com/Genymobile/scrcpy/releases/tag/v3.3.3>.
- Relay shape follows Tango Bridge (`tango-adb/bridge-rs`, MIT),
  <https://github.com/tango-adb/bridge-rs>.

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

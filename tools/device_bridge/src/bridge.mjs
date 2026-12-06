// Authenticated WebSocket <-> ADB Server relay.
//
// The browser side is Tango (@yume-chan/adb). This process only forwards raw
// ADB Server bytes to 127.0.0.1:5037; it does not parse ADB or scrcpy packets.
// The relay shape follows tango-adb/bridge-rs (MIT):
// https://github.com/tango-adb/bridge-rs/blob/main/src/main.rs

import { createHmac, timingSafeEqual } from "node:crypto";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { connect } from "node:net";
import { fileURLToPath } from "node:url";
import { WebSocket, WebSocketServer } from "ws";

const host = process.env.DEVICE_BRIDGE_HOST ?? "127.0.0.1";
const port = Number(process.env.DEVICE_BRIDGE_PORT ?? 15038);
const secret = process.env.DEVICE_BRIDGE_SECRET ?? "";
const adbHost = process.env.ADB_SERVER_HOST ?? "127.0.0.1";
const adbPort = Number(process.env.ADB_SERVER_PORT ?? 5037);
const scrcpyServerPath =
  process.env.DEVICE_BRIDGE_SCRCPY_SERVER ??
  fileURLToPath(new URL("../assets/scrcpy-server-v3.3.3", import.meta.url));
const allowedOrigins = new Set(
  (
    process.env.DEVICE_BRIDGE_ALLOWED_ORIGINS ??
    "https://chen.daqiangplatform.com,http://localhost:5173,http://127.0.0.1:5173"
  )
    .split(",")
    .map((value) => value.trim())
    .filter(Boolean),
);

if (!Number.isInteger(port) || port <= 0 || port > 65535) {
  throw new Error("DEVICE_BRIDGE_PORT must be an integer between 1 and 65535");
}
if (secret.length < 32) {
  throw new Error("DEVICE_BRIDGE_SECRET must be at least 32 characters");
}

function tokenFrom(request, url) {
  const query = url.searchParams.get("token");
  if (query) return query;
  const header = request.headers.authorization ?? "";
  return header.startsWith("Bearer ") ? header.slice(7) : "";
}

function decodeSignedToken(raw) {
  if (!raw) return undefined;
  const parts = raw.split(".");
  if (parts.length !== 2) return undefined;
  const [body, signature] = parts;
  const expected = createHmac("sha256", secret).update(body).digest("base64url");
  const actualBuffer = Buffer.from(signature, "base64url");
  const expectedBuffer = Buffer.from(expected, "base64url");
  if (
    actualBuffer.length !== expectedBuffer.length ||
    !timingSafeEqual(actualBuffer, expectedBuffer)
  ) {
    return undefined;
  }
  let payload;
  try {
    payload = JSON.parse(Buffer.from(body, "base64url").toString("utf8"));
  } catch {
    return undefined;
  }
  if (payload?.v !== 1) return undefined;
  if (typeof payload.exp !== "number" || payload.exp * 1000 <= Date.now()) {
    return undefined;
  }
  return payload;
}

function verifyToken(raw) {
  const payload = decodeSignedToken(raw);
  return payload?.aud === "tts-erp-device-bridge" ? payload : undefined;
}

function verifyAdminToken(raw) {
  const payload = decodeSignedToken(raw);
  return payload?.aud === "tts-erp-device-bridge-admin" &&
    payload?.scope === "close-session"
    ? payload
    : undefined;
}

async function readJsonBody(request, limit = 8192) {
  const chunks = [];
  let size = 0;
  for await (const chunk of request) {
    size += chunk.length;
    if (size > limit) return undefined;
    chunks.push(chunk);
  }
  try {
    return JSON.parse(Buffer.concat(chunks).toString("utf8"));
  } catch {
    return undefined;
  }
}

function applyCors(request, response) {
  const origin = request.headers.origin;
  if (origin && allowedOrigins.has(origin)) {
    response.setHeader("Access-Control-Allow-Origin", origin);
  }
  response.setHeader("Vary", "Origin");
  response.setHeader("Access-Control-Allow-Headers", "Authorization, Content-Type");
  response.setHeader("Access-Control-Allow-Methods", "GET, POST, OPTIONS");
}

const sessions = new Map();

function registerSession(payload, ws) {
  if (!payload?.sid || !payload?.serial) return;
  const sid = String(payload.sid);
  let entry = sessions.get(sid);
  if (!entry) {
    entry = { serial: String(payload.serial), sockets: new Set() };
    sessions.set(sid, entry);
  }
  entry.sockets.add(ws);
  ws.on("close", () => {
    entry.sockets.delete(ws);
    if (entry.sockets.size === 0) sessions.delete(sid);
  });
}

const server = createServer(async (request, response) => {
  const url = new URL(request.url ?? "/", "http://localhost");
  applyCors(request, response);

  if (request.method === "OPTIONS") {
    response.writeHead(204).end();
    return;
  }

  if (request.method === "GET" && url.pathname === "/healthz") {
    response.writeHead(200, { "Content-Type": "application/json" });
    response.end(JSON.stringify({ status: "ok", service: "tts-erp-device-bridge" }));
    return;
  }

  if (request.method === "GET" && url.pathname === "/scrcpy-server") {
    if (!verifyToken(tokenFrom(request, url))) {
      response.writeHead(401).end("Unauthorized");
      return;
    }
    try {
      const data = await readFile(scrcpyServerPath);
      response.writeHead(200, {
        "Content-Type": "application/octet-stream",
        "Content-Length": data.length,
        "Cache-Control": "no-store",
      });
      response.end(data);
    } catch {
      response.writeHead(503).end("scrcpy server binary is not installed");
    }
    return;
  }

  if (request.method === "POST" && url.pathname === "/sessions/close") {
    const header = request.headers.authorization ?? "";
    const token = header.startsWith("Bearer ") ? header.slice(7) : "";
    if (!verifyAdminToken(token)) {
      response.writeHead(401).end("Unauthorized");
      return;
    }
    const body = await readJsonBody(request);
    if (
      !body ||
      typeof body.serial !== "string" ||
      typeof body.exceptSid !== "string"
    ) {
      response.writeHead(400).end("Bad Request");
      return;
    }
    let closed = 0;
    for (const [sid, entry] of sessions) {
      if (entry.serial !== body.serial || sid === body.exceptSid) continue;
      for (const ws of entry.sockets) {
        try {
          ws.close(4001, "control preempted");
          closed += 1;
        } catch {
          // Already closing.
        }
      }
      sessions.delete(sid);
    }
    response.writeHead(200, { "Content-Type": "application/json" });
    response.end(JSON.stringify({ closed }));
    return;
  }

  response.writeHead(404).end();
});

const sockets = new WebSocketServer({ noServer: true, maxPayload: 8 * 1024 * 1024 });

function relay(ws, adb) {
  let paused = false;
  const resumeTimer = setInterval(() => {
    if (ws.readyState !== WebSocket.OPEN) return;
    if (paused && ws.bufferedAmount < 1 * 1024 * 1024) {
      paused = false;
      adb.resume();
    }
  }, 20);

  adb.on("data", (chunk) => {
    if (ws.readyState !== WebSocket.OPEN) return;
    try {
      ws.send(chunk, { binary: true });
    } catch {
      adb.destroy();
      return;
    }
    if (!paused && ws.bufferedAmount > 4 * 1024 * 1024) {
      paused = true;
      adb.pause();
    }
  });

  ws.on("message", (data, isBinary) => {
    if (!isBinary || adb.destroyed) return;
    try {
      adb.write(Buffer.isBuffer(data) ? data : Buffer.from(data));
    } catch {
      adb.destroy();
    }
  });

  const closeFromClient = () => {
    clearInterval(resumeTimer);
    if (!adb.destroyed) adb.destroy();
  };

  const closeFromAdb = () => {
    clearInterval(resumeTimer);
    if (ws.readyState !== WebSocket.OPEN) return;
    // The last ADB response may still be queued. Closing immediately can make
    // frp/Nginx truncate it (observed with host:devices). Drain first.
    const started = Date.now();
    const drain = setInterval(() => {
      if (
        ws.readyState !== WebSocket.OPEN ||
        ws.bufferedAmount === 0 ||
        Date.now() - started > 1000
      ) {
        clearInterval(drain);
        try {
          ws.close();
        } catch {
          // Already closing.
        }
      }
    }, 10);
  };

  ws.on("close", closeFromClient);
  ws.on("error", closeFromClient);
  adb.on("close", closeFromAdb);
  adb.on("error", closeFromAdb);
}

server.on("upgrade", (request, socket, head) => {
  const url = new URL(request.url ?? "/", "http://localhost");
  if (url.pathname !== "/bridge") {
    socket.destroy();
    return;
  }

  const origin = request.headers.origin;
  if (origin && !allowedOrigins.has(origin)) {
    socket.write("HTTP/1.1 403 Forbidden\r\n\r\n");
    socket.destroy();
    return;
  }
  const payload = verifyToken(tokenFrom(request, url));
  if (!payload) {
    socket.write("HTTP/1.1 401 Unauthorized\r\n\r\n");
    socket.destroy();
    return;
  }

  const adb = connect({ host: adbHost, port: adbPort });
  adb.setNoDelay(true);
  let upgraded = false;
  adb.once("connect", () => {
    upgraded = true;
    sockets.handleUpgrade(request, socket, head, (ws) => {
      registerSession(payload, ws);
      relay(ws, adb);
    });
  });
  adb.once("error", () => {
    if (!upgraded) {
      socket.write("HTTP/1.1 502 Bad Gateway\r\n\r\n");
      socket.destroy();
    }
  });
});

server.listen(port, host, () => {
  console.log(`device bridge listening on http://${host}:${port}`);
  console.log(`ADB server target ${adbHost}:${adbPort}`);
});

import { AdbReverseNotSupportedError, type AdbServerClient } from '@yume-chan/adb';
import { MaybeConsumable, ReadableStream } from '@yume-chan/stream-extra';

interface SessionBase {
  expiresAt: string;
  deviceSerial: string;
  sessionId: string;
  generation: number;
  mode: 'hold' | 'idle';
  automationBusy?: boolean;
}

export interface LegacySession extends SessionBase {
  transport?: 'legacy';
  bridgeUrl: string;
  token: string;
}
export interface AgentSession extends SessionBase {
  transport: 'agent-stream-v1';
  gatewayUrl: string;
  ticket: string;
  ticketExpiresAt: string;
}
export type DeviceControlSession = LegacySession | AgentSession;

const SERIAL = /^[A-Za-z0-9]{4,64}$/;

export function decodeDeviceControlSession(raw: unknown): DeviceControlSession {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new Error('设备操控会话格式无效');
  const row = raw as Record<string, unknown>;
  const bridgeUrl = typeof row.bridgeUrl === 'string' ? row.bridgeUrl : '';
  const token = typeof row.token === 'string' ? row.token : '';
  const expiresAt = typeof row.expiresAt === 'string' ? row.expiresAt : '';
  const deviceSerial = typeof row.deviceSerial === 'string' ? row.deviceSerial : '';
  const sessionId = typeof row.sessionId === 'string' ? row.sessionId : '';
  const generation = typeof row.generation === 'number' && Number.isSafeInteger(row.generation) && row.generation > 0
    ? row.generation : 0;
  if (!SERIAL.test(deviceSerial) || !expiresAt
      || !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(sessionId)
      || !generation) {
    throw new Error('设备操控会话格式无效');
  }
  if (row.transport === 'agent-stream-v1') {
    const { gatewayUrl, ticket, ticketExpiresAt } = row;
    if (typeof gatewayUrl !== 'string' || !gatewayUrl.startsWith('wss://') || /[?#\s]/.test(gatewayUrl)
        || typeof ticket !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(ticket)
        || typeof ticketExpiresAt !== 'string' || !(Date.parse(ticketExpiresAt) <= Date.parse(expiresAt))) {
      throw new Error('设备操控会话格式无效');
    }
    const url = new URL(gatewayUrl);
    if (url.username || url.password || !url.pathname.endsWith('/v2/device-agents/viewer')) throw new Error('网关地址无效');
    return { transport: row.transport, gatewayUrl, ticket, ticketExpiresAt, expiresAt, deviceSerial,
      sessionId, generation, mode: row.mode === 'hold' ? 'hold' : 'idle', automationBusy: row.automationBusy === true };
  }
  if ((row.transport !== undefined && row.transport !== 'legacy') || !/^https?:\/\//.test(bridgeUrl) || !token) {
    throw new Error('设备操控会话格式无效');
  }
  return {
    bridgeUrl,
    token,
    expiresAt,
    deviceSerial,
    sessionId,
    generation,
    mode: row.mode === 'hold' ? 'hold' : 'idle',
    automationBusy: row.automationBusy === true,
  };
}

function bridgePath(base: string, path: string): string {
  const url = new URL(base);
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  url.pathname = `${url.pathname.replace(/\/+$/, '')}${path}`;
  url.search = '';
  return url.toString();
}

export function deviceBridgeUrl(base: string): string {
  return bridgePath(base, '/bridge');
}

export function scrcpyServerUrl(base: string): string {
  const url = new URL(base);
  url.pathname = `${url.pathname.replace(/\/+$/, '')}/scrcpy-server`;
  url.search = '';
  return url.toString();
}

export class WebSocketServerConnector implements AdbServerClient.ServerConnector {
  readonly #url: string;
  readonly #token: string;
  #closed = false;
  readonly #connections = new Set<WebSocket>();
  readonly #onPreempted: (() => void) | undefined;

  constructor(url: string, token: string, onPreempted?: () => void, private readonly onBytes?: (size: number) => void) {
    this.#url = url;
    this.#token = token;
    this.#onPreempted = onPreempted;
  }

  async connect(): Promise<AdbServerClient.ServerConnection> {
    if (this.#closed) throw new Error('桥接会话已关闭');
    const socket = new WebSocket(this.#url);
    this.#connections.add(socket);
    socket.binaryType = 'arraybuffer';
    try {
      await new Promise<void>((resolve, reject) => {
        const fail = (message: string) => {
          clearTimeout(timeout);
          reject(new Error(message));
        };
        const timeout = setTimeout(() => fail('主机桥接连接或认证超时'), 8000);
        socket.onclose = socket.onerror = () => fail('连接主机桥接服务失败');
        socket.onopen = () => {
          try { socket.send(JSON.stringify({ type: 'authenticate', token: this.#token })); }
          catch { fail('主机桥接认证失败'); }
        };
        socket.onmessage = (event) => {
          try {
            if (typeof event.data !== 'string' || JSON.parse(event.data).type !== 'authenticated') throw new Error();
            clearTimeout(timeout);
            resolve();
          } catch { fail('主机桥接认证响应无效'); }
        };
      });
      if (this.#closed) throw new Error('桥接会话已关闭');
    } catch (reason) {
      this.#connections.delete(socket);
      socket.close();
      throw reason;
    }

    let controller: ReadableStreamDefaultController<Uint8Array> | undefined;
    const readable = new ReadableStream<Uint8Array>({
      start(value) {
        controller = value;
      },
      cancel() {
        socket.close();
      },
    });

    let settled = false;
    let resolveClosed: (() => void) | undefined;
    const closed = new Promise<undefined>((resolve) => {
      resolveClosed = () => resolve(undefined);
    });

    socket.onmessage = (event) => {
      try {
        this.onBytes?.((event.data as ArrayBuffer).byteLength);
        controller?.enqueue(new Uint8Array(event.data as ArrayBuffer));
      } catch {
        // The readable side may already be closed.
      }
    };
    socket.onclose = (event) => {
      this.#connections.delete(socket);
      if (event.code === 4001) this.#onPreempted?.();
      try {
        controller?.close();
      } catch {
        // The readable side may already be errored.
      }
      if (!settled) {
        settled = true;
        resolveClosed?.();
      }
    };
    socket.onerror = () => {
      this.#connections.delete(socket);
      try {
        controller?.error(new Error('主机桥接连接失败'));
      } catch {
        // The readable side may already be closed.
      }
      if (!settled) {
        settled = true;
        resolveClosed?.();
      }
    };

    const writable = new MaybeConsumable.WritableStream<Uint8Array>({
      write(chunk) {
        if (socket.readyState === WebSocket.OPEN) socket.send(new Uint8Array(chunk));
      },
      close() {
        socket.close();
      },
    });

    return {
      readable,
      writable,
      closed,
      close() {
        socket.close();
      },
    };
  }

  addReverseTunnel(): never {
    throw new AdbReverseNotSupportedError();
  }

  removeReverseTunnel(): never {
    throw new AdbReverseNotSupportedError();
  }

  clearReverseTunnels(): never {
    throw new AdbReverseNotSupportedError();
  }

  close(): void {
    this.#closed = true;
    for (const socket of this.#connections) socket.close();
    this.#connections.clear();
  }
}

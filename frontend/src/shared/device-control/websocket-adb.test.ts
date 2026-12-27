import { afterEach, describe, expect, it, vi } from 'vitest';
import { decodeDeviceControlSession, deviceBridgeUrl, scrcpyServerUrl, WebSocketServerConnector } from './websocket-adb';

const valid = {
  bridgeUrl: 'https://devices.example.com',
  token: 'payload.signature',
  expiresAt: '2026-12-06T12:00:00+00:00',
  deviceSerial: '2d1a8b73',
  sessionId: '123e4567-e89b-12d3-a456-426614174000',
  generation: 1,
  mode: 'hold',
  automationBusy: false,
};

afterEach(() => vi.unstubAllGlobals());

describe('device control session', () => {
  it('accepts a complete session', () => {
    expect(decodeDeviceControlSession(valid)).toEqual(valid);
  });

  it('rejects malformed or incomplete sessions', () => {
    for (const value of [
      null,
      {},
      { ...valid, token: '' },
      { ...valid, bridgeUrl: 'javascript:alert(1)' },
      { ...valid, deviceSerial: 'not a serial' },
      { ...valid, expiresAt: '' },
    ]) {
      expect(() => decodeDeviceControlSession(value)).toThrow('设备操控会话格式无效');
    }
  });

  it('builds websocket and scrcpy-server URLs without credentials in the query', () => {
    expect(deviceBridgeUrl('https://devices.example.com/base/')).toBe(
      'wss://devices.example.com/base/bridge',
    );
    expect(deviceBridgeUrl('http://127.0.0.1:15038')).toBe(
      'ws://127.0.0.1:15038/bridge',
    );
    expect(scrcpyServerUrl('https://devices.example.com/base')).toBe(
      'https://devices.example.com/base/scrcpy-server',
    );
  });

  it('closes a socket while the bridge handshake is still pending', async () => {
    const close = vi.fn();
    vi.stubGlobal('WebSocket', class {
      onclose?: () => void;
      close() { close(); this.onclose?.(); }
    });
    const connector = new WebSocketServerConnector('wss://test.invalid/bridge', 'TEST');
    const result = connector.connect();
    connector.close();
    await expect(result).rejects.toThrow('连接主机桥接服务失败');
    await expect(connector.connect()).rejects.toThrow('桥接会话已关闭');
    expect(close).toHaveBeenCalled();
  });

  it('authenticates a new websocket with a first-frame token instead of its URL', async () => {
    const sockets: FakeWebSocket[] = [];
    class FakeWebSocket {
      static readonly OPEN = 1;
      readonly url: string;
      binaryType = '';
      readyState = 0;
      onopen: (() => void) | null = null;
      onmessage: ((event: { data: unknown }) => void) | null = null;
      onclose: ((event: { code: number }) => void) | null = null;
      onerror: (() => void) | null = null;
      constructor(url: string) {
        this.url = url;
        sockets.push(this);
        queueMicrotask(() => { this.readyState = 1; this.onopen?.(); });
      }
      send(data: unknown) {
        const auth = JSON.parse(String(data));
        expect(auth).toEqual({ type: 'authenticate', token: 'TEST_secret' });
        queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ type: 'authenticated' }) }));
      }
      close() { this.onclose?.({ code: 1000 }); }
    }
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const connector = new WebSocketServerConnector('wss://devices.example.com/bridge', 'TEST_secret');
    const connection = await connector.connect();
    expect(sockets[0].url).not.toContain('TEST_secret');
    await connection.close();
  });
});

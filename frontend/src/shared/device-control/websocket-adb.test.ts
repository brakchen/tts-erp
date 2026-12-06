import { describe, expect, it } from 'vitest';
import { decodeDeviceControlSession, deviceBridgeUrl, scrcpyServerUrl } from './websocket-adb';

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

  it('builds websocket and scrcpy-server URLs without losing the bridge path', () => {
    expect(deviceBridgeUrl('https://devices.example.com/base/', 'a.b')).toBe(
      'wss://devices.example.com/base/bridge?token=a.b',
    );
    expect(deviceBridgeUrl('http://127.0.0.1:15038', 'a b')).toBe(
      'ws://127.0.0.1:15038/bridge?token=a%20b',
    );
    expect(scrcpyServerUrl('https://devices.example.com/base', 'a.b')).toBe(
      'https://devices.example.com/base/scrcpy-server?token=a.b',
    );
  });
});

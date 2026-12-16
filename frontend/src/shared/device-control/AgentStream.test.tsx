import { act, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import DeviceControlDialog from './DeviceControlDialog';
import { contentPoint } from './AgentStream';
import { decodeDeviceControlSession, type AgentSession } from './websocket-adb';

const session: AgentSession = {
  transport: 'agent-stream-v1', gatewayUrl: 'wss://test.invalid/v2/device-agents/viewer',
  sessionId: '00000000-0000-4000-8000-000000000001', deviceSerial: 'TEST01', generation: 2,
  mode: 'idle', ticket: 'T'.repeat(43), expiresAt: '2035-01-01T00:01:30Z', ticketExpiresAt: '2035-01-01T00:00:30Z',
};

class Socket {
  static all: Socket[] = [];
  static OPEN = 1;
  readyState = 1;
  onopen?: () => void;
  onclose?: (event: {code: number}) => void;
  send = vi.fn();
  close = vi.fn();
  constructor(readonly url: string) { Socket.all.push(this); }
}
afterEach(() => { Socket.all = []; vi.unstubAllGlobals(); });

it('映射正向画面，拒绝黑边及未知传输和查询票据', () => {
  expect(contentPoint(new DOMRect(0, 0, 400, 400), 100, 200, 99, 200)).toBeUndefined();
  expect(contentPoint(new DOMRect(0, 0, 400, 400), 100, 200, 100, 200)).toEqual({ x: 0, y: .5 });
  expect(contentPoint(new DOMRect(0, 0, 400, 400), 200, 100, 400, 300)).toEqual({ x: 1, y: 1 });
  expect(() => decodeDeviceControlSession({ ...session, gatewayUrl: session.gatewayUrl + '?ticket=TEST' })).toThrow();
  expect(() => decodeDeviceControlSession({ ...session, transport: 'unknown' })).toThrow();
});

it('只在首帧发送票据，重连换票，强抢停止，卸载释放', async () => {
  vi.stubGlobal('WebSocket', Socket);
  vi.stubGlobal('VideoDecoder', class {});
  const next = 'N'.repeat(43);
  const fetcher = vi.fn(async (path: string) => {
    if (path.endsWith('/token')) return new Response(JSON.stringify({ ...session, ticket: next }));
    return new Response('{}');
  });
  vi.stubGlobal('fetch', fetcher);
  const view = render(<DeviceControlDialog rootPath="/tts" open target={{ deviceSerial: 'TEST01' }}
    sessionOverride={session} onClose={() => {}} />);
  await waitFor(() => expect(Socket.all).toHaveLength(1));
  const first = Socket.all[0];
  expect(first.url).toBe(session.gatewayUrl);
  first.onopen?.();
  expect(JSON.parse(first.send.mock.calls[0][0])).toEqual({ type: 'attach', ticket: session.ticket });
  expect(screen.queryByLabelText('发送文字到手机')).toBeNull();
  await act(async () => first.onclose?.({ code: 1006 }));
  await waitFor(() => expect(Socket.all).toHaveLength(2), { timeout: 3000 });
  const second = Socket.all[1];
  second.onopen?.();
  expect(JSON.parse(second.send.mock.calls[0][0]).ticket).toBe(next);
  await act(async () => second.onclose?.({ code: 4001 }));
  await screen.findByText('设备已被其他会话接管');
  window.dispatchEvent(new Event('pagehide'));
  view.unmount();
  expect(fetcher.mock.calls.map(([url]) => url.split('/').pop())).toEqual(['token', 'release']);
  expect(second.close).toHaveBeenCalled();
});

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { Toast, toastQueue } from '@heroui/react';
import DeviceControlDialog from './DeviceControlDialog';
import { contentPoint } from './AgentStream';
import { decodeDeviceControlSession, type AgentSession, type LegacySession } from './websocket-adb';

const legacyMocks = vi.hoisted(() => ({
  createAdb: vi.fn(),
  pushServer: vi.fn(),
  start: vi.fn(),
  controller: {
    injectText: vi.fn(),
    injectKeyCode: vi.fn(),
    injectTouch: vi.fn(),
    injectScroll: vi.fn(),
    backOrScreenOn: vi.fn(),
  },
}));

vi.mock('@yume-chan/adb', () => ({
  AdbServerClient: class {
    createAdb(...args: unknown[]) { return legacyMocks.createAdb(...args); }
  },
  AdbReverseNotSupportedError: class AdbReverseNotSupportedError extends Error {},
}));

vi.mock('@yume-chan/adb-scrcpy', () => ({
  AdbScrcpyClient: {
    pushServer: (...args: unknown[]) => legacyMocks.pushServer(...args),
    start: (...args: unknown[]) => legacyMocks.start(...args),
  },
  AdbScrcpyOptionsLatest: class {},
}));

vi.mock('@yume-chan/scrcpy-decoder-webcodecs', () => ({
  WebCodecsVideoDecoder: class {
    static isSupported = true;
    writable = {};
    dispose() {}
  },
  WebGLVideoFrameRenderer: class {
    static isSupported = false;
  },
  BitmapVideoFrameRenderer: class {},
}));

vi.mock('./websocket-adb', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./websocket-adb')>();
  return {
    ...actual,
    WebSocketServerConnector: class {
      close() {}
    },
  };
});

const session: AgentSession = {
  transport: 'agent-stream-v1', gatewayUrl: 'wss://test.invalid/v2/device-agents/viewer',
  sessionId: '00000000-0000-4000-8000-000000000001', deviceSerial: 'TEST01', generation: 2,
  mode: 'idle', ticket: 'T'.repeat(43), expiresAt: '2035-01-01T00:01:30Z', ticketExpiresAt: '2035-01-01T00:00:30Z',
};

const legacySession: LegacySession = {
  transport: 'legacy', bridgeUrl: 'https://test.invalid/bridge', token: 'TEST_TOKEN',
  sessionId: '00000000-0000-4000-8000-000000000002', deviceSerial: 'TEST01', generation: 1,
  mode: 'idle', expiresAt: '2035-01-01T00:01:30Z',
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
afterEach(() => { toastQueue.clear(); Socket.all = []; vi.unstubAllGlobals(); });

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
  const view = render(<><DeviceControlDialog rootPath="/tts" open target={{ deviceSerial: 'TEST01' }}
    sessionOverride={session} onClose={() => {}} /><Toast.Provider /></>);
  await waitFor(() => expect(Socket.all).toHaveLength(1));
  const first = Socket.all[0];
  expect(first.url).toBe(session.gatewayUrl);
  first.onopen?.();
  expect(JSON.parse(first.send.mock.calls[0][0])).toEqual({ type: 'attach', ticket: session.ticket });
  expect(screen.getByLabelText('发送文字到手机')).toBeInTheDocument();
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

async function openLegacy() {
  const videoDone = new Promise<void>(() => {});
  legacyMocks.createAdb.mockResolvedValue({ close: vi.fn(async () => {}) });
  legacyMocks.pushServer.mockResolvedValue(undefined);
  legacyMocks.start.mockResolvedValue({
    output: { pipeTo: () => Promise.resolve() },
    videoStream: Promise.resolve({ metadata: { codec: 'h264' }, stream: { pipeTo: () => videoDone } }),
    controller: legacyMocks.controller,
    close: vi.fn(async () => {}),
  });
  legacyMocks.controller.injectKeyCode.mockReset().mockResolvedValue(undefined);
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    return url.endsWith('/scrcpy-server') ? new Response(new Uint8Array([1, 2, 3])) : new Response('{}');
  }));
  render(<DeviceControlDialog rootPath="/tts" open target={{ deviceSerial: 'TEST01' }}
    sessionOverride={legacySession} onClose={() => {}} />);
  await waitFor(() => expect(screen.getByLabelText('手机键盘输入')).toBeEnabled());
  return screen.getByLabelText('手机键盘输入');
}

it('键盘输入层不会隐藏或拦截画面指针', async () => {
  const input = await openLegacy();
  expect(input).not.toHaveClass('cursor-none');
  expect(input).toHaveClass('pointer-events-none');
});

it('重连不会禁用键盘输入框或阻止恢复焦点', async () => {
  vi.stubGlobal('WebSocket', Socket);
  vi.stubGlobal('VideoDecoder', class {});
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(session))));
  const view = render(<DeviceControlDialog rootPath="/tts" open target={{ deviceSerial: 'TEST01' }}
    sessionOverride={session} onClose={() => {}} />);
  await waitFor(() => expect(Socket.all).toHaveLength(1));
  await act(async () => Socket.all[0].onclose?.({ code: 1006 }));
  await waitFor(() => expect(Socket.all).toHaveLength(2), { timeout: 3000 });
  const input = screen.getByLabelText('手机键盘输入');
  expect(input).not.toBeDisabled();
  input.focus();
  expect(document.activeElement).toBe(input);
  view.unmount();
});

it('非流媒体阶段发送文字不会清空草稿', async () => {
  vi.stubGlobal('WebSocket', Socket);
  vi.stubGlobal('VideoDecoder', class {});
  const view = render(<DeviceControlDialog rootPath="/tts" open target={{ deviceSerial: 'TEST01' }}
    sessionOverride={session} onClose={() => {}} />);
  await waitFor(() => expect(Socket.all).toHaveLength(1));
  const manual = screen.getByLabelText('发送文字到手机');
  fireEvent.change(manual, { target: { value: 'TEST 草稿' } });
  fireEvent.keyDown(manual, { key: 'Enter' });
  expect(manual).toHaveValue('TEST 草稿');
  view.unmount();
});

it('legacy 路径在文本发送完成前不会提前注入后续按键', async () => {
  let finish: (() => void) | undefined;
  legacyMocks.controller.injectText.mockReset().mockImplementation(() => new Promise<void>((resolve) => { finish = resolve; }));
  const input = await openLegacy();
  fireEvent.keyDown(input, { key: 'a' });
  fireEvent.keyDown(input, { key: 'Backspace' });
  await waitFor(() => expect(legacyMocks.controller.injectText).toHaveBeenCalledWith('a'));
  expect(legacyMocks.controller.injectKeyCode).not.toHaveBeenCalled();
  finish?.();
  await waitFor(() => expect(legacyMocks.controller.injectKeyCode).toHaveBeenCalledTimes(2));
  expect(legacyMocks.controller.injectKeyCode.mock.calls.map(([args]) => [args.action, args.keyCode]))
    .toEqual([[0, 67], [1, 67]]);
});

it('legacy 路径直接字符、映射按键和手工文本都调用 controller', async () => {
  legacyMocks.controller.injectText.mockReset();
  legacyMocks.controller.injectText.mockResolvedValue(undefined);
  const input = await openLegacy();
  input.focus();
  fireEvent.keyDown(input, { key: 'a' });
  await waitFor(() => expect(legacyMocks.controller.injectText).toHaveBeenCalledWith('a'));
  fireEvent.keyDown(input, { key: 'ArrowLeft' });
  await waitFor(() => expect(legacyMocks.controller.injectKeyCode).toHaveBeenCalledTimes(2));
  expect(legacyMocks.controller.injectKeyCode.mock.calls.map(([args]) => [args.action, args.keyCode]))
    .toEqual([[0, 21], [1, 21]]);
  const manual = screen.getByLabelText('发送文字到手机');
  fireEvent.change(manual, { target: { value: '手工 文本' } });
  const user = userEvent.setup();
  await user.click(screen.getByRole('button', { name: '发送文字' }));
  await waitFor(() => expect(legacyMocks.controller.injectText).toHaveBeenLastCalledWith('手工 文本'));
});

it('legacy 路径按分片顺序逐个 injectText，不并发也不乱序', async () => {
  const waiting: Array<{ value: string; resolve: () => void }> = [];
  legacyMocks.controller.injectText.mockReset();
  legacyMocks.controller.injectText.mockImplementation((value: string) => new Promise<void>((resolve) => {
    waiting.push({ value, resolve });
  }));
  const input = await openLegacy();
  const long = '🙂'.repeat(301);
  const manual = screen.getByLabelText('发送文字到手机');
  fireEvent.change(manual, { target: { value: long } });
  const user = userEvent.setup();
  await user.click(screen.getByRole('button', { name: '发送文字' }));
  await waitFor(() => expect(waiting).toHaveLength(1));
  expect(waiting[0].value).toBe('🙂'.repeat(300));
  fireEvent.keyDown(input, { key: 'x' });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(waiting).toHaveLength(1);
  waiting[0].resolve();
  await waitFor(() => expect(waiting).toHaveLength(2));
  expect(waiting[1].value).toBe('🙂');
  waiting[1].resolve();
  await waitFor(() => expect(waiting).toHaveLength(3));
  expect(waiting[2].value).toBe('x');
  waiting[2].resolve();
  await waitFor(() => expect(legacyMocks.controller.injectText).toHaveBeenCalledTimes(3));
  expect(legacyMocks.controller.injectText.mock.calls.map(([value]) => value))
    .toEqual(['🙂'.repeat(300), '🙂', 'x']);
});

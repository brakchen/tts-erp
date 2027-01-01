import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useRef } from 'react';
import { useRemoteInput } from './useRemoteInput';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { Toast, toastQueue } from '@heroui/react';
import DeviceControlDialog from './DeviceControlDialog';
import { AgentStream, contentPoint } from './AgentStream';
import { DirectVideo } from './DirectVideo';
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
    constructor({ renderer }: { renderer: { draw: (frame: object) => void } }) {
      setTimeout(() => renderer.draw({}), 0);
    }
    writable = {};
    dispose() {}
  },
  WebGLVideoFrameRenderer: class {
    static isSupported = false;
  },
  BitmapVideoFrameRenderer: class { draw() {} setSize() {} },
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
  onmessage?: (event: {data: string | ArrayBuffer}) => void;
  send = vi.fn();
  close = vi.fn();
  constructor(readonly url: string) { Socket.all.push(this); }
}
afterEach(() => { vi.useRealTimers(); toastQueue.clear(); Socket.all = []; vi.unstubAllGlobals(); });

function openStream(firstTimestamp = 0, flowControl?: string, frameSync?: string, atomicTap?: string) {
  vi.useFakeTimers();
  vi.stubGlobal('WebSocket', Socket);
  const decoders: Decoder[] = [];
  class Chunk {
    constructor(readonly chunk: EncodedVideoChunkInit) {}
    get byteLength() { return this.chunk.data.byteLength; }
  }
  class Decoder {
    constructor(readonly callbacks: VideoDecoderInit) { decoders.push(this); }
    configure = vi.fn();
    decodeQueueSize = 0;
    decode = vi.fn((_chunk: Chunk) => { this.decodeQueueSize++; });
    close = vi.fn();
    ondequeue: ((event: Event) => void) | null = null;
    dequeue() {
      this.decodeQueueSize = 0;
      this.ondequeue?.(new Event('dequeue'));
    }
    paint(timestamp?: number) {
      this.decodeQueueSize = 0;
      const close = vi.fn();
      this.callbacks.output({ close, timestamp } as unknown as VideoFrame);
      expect(close).toHaveBeenCalledOnce();
    }
  }
  vi.stubGlobal('VideoDecoder', Decoder);
  vi.stubGlobal('EncodedVideoChunk', Chunk);
  const drawImage = vi.fn();
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage } as unknown as CanvasRenderingContext2D);
  vi.spyOn(HTMLCanvasElement.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 400, 800));
  const stream = new AgentStream();
  const host = document.createElement('div');
  const events = { onFrame: vi.fn(), onInput: vi.fn(), onBytes: vi.fn(), onDisplay: vi.fn(), onLag: vi.fn(), onDirect: vi.fn() };
  const started = vi.fn();
  const result = stream.run(session, host, started, events);
  const socket = Socket.all[0];
  socket.onopen?.();
  const display = (displayVersion: number, mode = flowControl, tap = atomicTap) => socket.onmessage?.({ data: JSON.stringify({
    atomicTap: tap,
    directVideo: displayVersion === 1 && frameSync === 'test-direct' ? 'rtc-v1' : undefined,
    type: 'meta', width: 400, height: 800, displayVersion, codec: 'avc1.42c01e', rotation: 0, flowControl: mode, frameSync,
  }) });
  const packet = (type: number, timestamp = 0, payloadSize = 4) => {
    const data = new Uint8Array(9 + payloadSize);
    data[0] = type;
    data.set([0, 0, 1, 5], 9);
    new DataView(data.buffer).setBigUint64(1, BigInt(timestamp));
    socket.onmessage?.({ data: data.buffer });
  };
  display(1);
  packet(1);
  packet(2, firstTimestamp);
  return { stream, host, result, events, started, socket, decoders, display, packet, drawImage };
}

it('直连在关键帧边界接管，旧中转包只回执，转屏回到中转并忽略旧通道', async () => {
  let peer!: DirectVideo;
  vi.spyOn(DirectVideo.prototype, 'start').mockImplementation(function(this: DirectVideo) { peer = this; });
  const { stream, events, result, decoders, socket, packet, display } = openStream(0, 'ack-v1', 'test-direct');
  decoders[0].paint();
  const part = (type: number) => {
    const data = new Uint8Array(13);
    data[0] = type;
    data.set([0, 0, 1, 5], 9);
    peer['packet'](data);
  };
  part(1);
  expect(events.onDirect).not.toHaveBeenCalled();
  part(2);
  part(3);
  expect(events.onDirect).toHaveBeenCalledOnce();
  expect(decoders[1].decode).toHaveBeenCalledTimes(2);
  packet(3);
  expect(decoders[1].decode).toHaveBeenCalledTimes(2);
  expect(JSON.parse(socket.send.mock.calls.at(-1)![0])).toEqual({ type: 'videoAck', count: 2 });
  display(2);
  peer['lost']();
  part(3);
  packet(1);
  packet(2);
  expect(decoders[2].decode).toHaveBeenCalledOnce();
  stream.close();
  expect(await result).toBe(1000);
});

it('已建立的直连异常退出后通过原租约恢复', async () => {
  let peer!: DirectVideo;
  vi.spyOn(DirectVideo.prototype, 'start').mockImplementation(function(this: DirectVideo) { peer = this; });
  const { result } = openStream(0, 'ack-v1', 'test-direct');
  peer['lost']();
  expect(await result).toBe(1006);
});

it('只统计有效视频包、已绘制帧和已发送输入，静止画面保持连接', async () => {
  const { stream, host, result, events, started, socket, decoders, packet } = openStream();
  expect(events.onDisplay).toHaveBeenCalledWith(400, 800, false);
  expect(events.onBytes.mock.calls).toEqual([[13], [13]]);
  expect(events.onFrame).not.toHaveBeenCalled();
  expect(stream.text('尚未就绪')).toBe(false);
  decoders[0].paint();
  packet(3);
  decoders[0].paint();
  expect(events.onFrame).toHaveBeenCalledTimes(2);
  expect(started).toHaveBeenCalledOnce();
  expect(stream.text('测试')).toBe(true);
  stream.key('home');
  expect(events.onInput).toHaveBeenCalledTimes(2);
  vi.advanceTimersByTime(90_000);
  expect(socket.close).not.toHaveBeenCalled();
  stream.close();
  expect(await result).toBe(1000);
  expect(host.childElementCount).toBe(0);
  expect(stream.text('已关闭')).toBe(false);
  decoders[0].paint();
  expect(events.onFrame).toHaveBeenCalledTimes(2);
});

it('协商后只确认视频帧，收帧计数跨旋转延续且与输入序号独立', () => {
  const { stream, events, socket, decoders, packet, display } = openStream(0, 'ack-v1');
  expect(events.onDisplay).toHaveBeenCalledWith(400, 800, true);
  expect(JSON.parse(socket.send.mock.calls[1][0])).toEqual({ type: 'videoAck', count: 1 });
  expect(events.onInput).not.toHaveBeenCalled();
  expect(events.onFrame).not.toHaveBeenCalled();
  decoders[0].paint(0);
  stream.key('home');
  packet(3, 10);
  display(2);
  packet(1);
  packet(2, 20);
  decoders[1].paint(20);
  stream.key('back');
  expect(socket.send.mock.calls.slice(1).map(([body]) => JSON.parse(body))).toEqual([
    { type: 'videoAck', count: 1 },
    { type: 'key', key: 'home', seq: 1 },
    { type: 'videoAck', count: 2 },
    { type: 'videoAck', count: 3 },
    { type: 'key', key: 'back', seq: 2 },
  ]);
  expect(events.onInput).toHaveBeenCalledTimes(2);
  stream.close();
});

it('不向旧网关或未知流控版本发送视频回执', () => {
  const { socket, display, packet, stream } = openStream();
  packet(3);
  display(2, 'unknown');
  packet(1);
  packet(2);
  packet(3);
  expect(socket.send).toHaveBeenCalledOnce();
  stream.close();
});

it('视频回执发送失败走网络恢复流程', async () => {
  const { socket, packet, result } = openStream(0, 'ack-v1');
  socket.send.mockImplementationOnce(() => { throw new Error('offline'); });
  packet(3);
  expect(await result).toBe(1006);
});

function openTimedStream(flowControl?: string, frameSync?: string) {
  const state = openStream(10_000_000, flowControl, frameSync);
  state.decoders[0].paint(10_000_000);
  const frame = (timestamp: number, type = 3) => {
    state.packet(type, timestamp);
    state.decoders.at(-1)!.paint(timestamp);
  };
  return { ...state, frame };
}

it('相对最低延迟多出三秒后取消手势并暂停输入，追到一秒内恢复操控', () => {
  const { stream, socket, frame, events, started } = openTimedStream();
  expect(events.onFrame).toHaveBeenLastCalledWith(undefined);
  vi.advanceTimersByTime(100);
  frame(11_100_000); // 比首帧快 1 秒，此后以这个偏移为准。
  vi.advanceTimersByTime(3100);
  frame(11_200_000);
  expect(events.onFrame).toHaveBeenLastCalledWith(3000);
  expect(events.onLag).not.toHaveBeenCalled();
  vi.advanceTimersByTime(101);
  stream.touch('down', 1, 100, 100);
  stream.touch('move', 1, 120, 120);
  frame(11_300_000);
  expect(events.onFrame).toHaveBeenLastCalledWith(3001);
  expect(events.onLag).toHaveBeenCalledOnce();
  expect(JSON.parse(socket.send.mock.calls.at(-1)![0])).toMatchObject({ type: 'touch', phase: 'cancel' });
  const sent = socket.send.mock.calls.length;
  stream.touch('up', 1, 120, 120);
  stream.touch('down', 2, 100, 100);
  stream.key('home');
  expect(stream.text('未追上')).toBe(false);
  vi.advanceTimersByTime(700);
  frame(13_900_000); // 仍落后 1101 ms。
  expect(started).toHaveBeenCalledOnce();
  expect(socket.send).toHaveBeenCalledTimes(sent);
  vi.advanceTimersByTime(200);
  frame(14_500_000);
  expect(started).toHaveBeenCalledTimes(2);
  expect(stream.text('已追上')).toBe(true);
  vi.advanceTimersByTime(5000);
  expect(socket.close).not.toHaveBeenCalled();
  stream.close();
});

it('旧帧和同一显示代的关键帧不能延长积压恢复窗口，1500ms 后重连', async () => {
  const { socket, frame, result, events } = openTimedStream();
  vi.advanceTimersByTime(5000);
  frame(11_000_000);
  expect(events.onLag).toHaveBeenCalledOnce();
  vi.advanceTimersByTime(1000);
  frame(12_000_000, 2);
  vi.advanceTimersByTime(499);
  frame(12_100_000);
  expect(events.onLag).toHaveBeenCalledOnce();
  expect(socket.close).not.toHaveBeenCalled();
  vi.advanceTimersByTime(1);
  expect(socket.close).toHaveBeenCalledOnce();
  expect(await result).toBe(1006);
});

function openSyncingStream(flowControl = 'ack-v1', frameSync = 'probe-v1') {
  const state = openTimedStream(flowControl, frameSync);
  vi.advanceTimersByTime(5000);
  state.frame(11_000_000);
  const probes = () => state.socket.send.mock.calls.map(([body]) => JSON.parse(body))
    .filter(message => message.type === 'videoProbe');
  const current = (reply: object) => state.socket.onmessage?.({ data: JSON.stringify({ ...reply, type: 'videoCurrent' }) });
  return { ...state, probes, current };
}

it('硬解未出画时收到第二个关键帧，软件回放完成后仍可确认静止画面', () => {
  const { packet, decoders, socket, stream } = openStream(10_000_000, 'ack-v1', 'probe-v1');
  packet(3, 10_300_000);
  packet(2, 11_000_000);
  decoders[0].callbacks.error(new DOMException());
  expect(decoders[1].decode).toHaveBeenCalledOnce();
  decoders[1].paint(11_000_000);
  vi.advanceTimersByTime(5000);
  packet(3, 12_000_000);
  decoders[1].paint(12_000_000);
  const sent = socket.send.mock.calls.map(([body]) => JSON.parse(body));
  expect(sent).toContainEqual({ type: 'videoProbe', id: 1, count: 4, displayVersion: 1 });
  stream.close();
});

it('最后一帧已绘制，网关在 500ms 内确认当前静止画面才恢复输入', () => {
  const { started, events, stream, socket, probes, current } = openSyncingStream();
  expect(probes()).toEqual([{ type: 'videoProbe', id: 1, count: 2, displayVersion: 1 }]);
  expect(events.onInput).not.toHaveBeenCalled();
  const first = probes()[0];
  current({ ...first, id: 2 });
  current({ ...first, count: 1 });
  current({ ...first, displayVersion: 2 });
  expect(stream.text('仍在同步')).toBe(false);
  vi.advanceTimersByTime(499);
  current(first);
  current(first);
  expect(started).toHaveBeenCalledTimes(2);
  expect(stream.text('已追平')).toBe(true);
  vi.advanceTimersByTime(5000);
  expect(probes()).toHaveLength(1);
  expect(socket.close).not.toHaveBeenCalled();
  stream.close();
});

it('已有未绘制帧或出现重复时间戳时，旧探测回复不能解锁', () => {
  const { stream, packet, decoders, probes, current, started } = openSyncingStream();
  const first = probes()[0];
  packet(3, 11_100_000);
  packet(3, 11_100_000);
  current(first);
  decoders[0].paint(11_100_000);
  vi.advanceTimersByTime(1000);
  expect(probes()).toHaveLength(1);
  expect(stream.text('旧画面')).toBe(false);
  decoders[0].paint(11_100_000);
  expect(probes()[1]).toEqual({ type: 'videoProbe', id: 2, count: 4, displayVersion: 1 });
  current(first);
  expect(started).toHaveBeenCalledOnce();
  current(probes()[1]);
  expect(started).toHaveBeenCalledTimes(2);
  stream.close();
});

it('探测限频，过期响应、静默和旧帧不能延长 4500ms 的同步时限', async () => {
  const { stream, frame, probes, current, result, started } = openSyncingStream();
  vi.advanceTimersByTime(500);
  current(probes()[0]);
  expect(stream.text('过期')).toBe(false);
  for (let i = 1; i < 40; i++) {
    vi.advanceTimersByTime(100);
    frame(11_000_000 + i * 1000);
  }
  expect(started).toHaveBeenCalledOnce();
  expect(probes()).toHaveLength(9);
  vi.advanceTimersByTime(100);
  expect(await result).toBe(1006);
  vi.advanceTimersByTime(5000);
  expect(probes()).toHaveLength(9);
});

it('新网关下允许 2.5 秒后原连接追平，无须等待探测回复', () => {
  const { stream, socket, frame, probes } = openSyncingStream();
  vi.advanceTimersByTime(2500);
  frame(17_000_000);
  expect(stream.text('已恢复')).toBe(true);
  const sent = probes().length;
  vi.advanceTimersByTime(5000);
  expect(probes()).toHaveLength(sent);
  expect(socket.close).not.toHaveBeenCalled();
  stream.close();
});

it('旋转和关闭会停止探测，旧显示代的响应不能恢复新画面', () => {
  const { stream, display, packet, decoders, probes, current } = openSyncingStream();
  display(2);
  current(probes()[0]);
  vi.advanceTimersByTime(1000);
  expect(probes()).toHaveLength(1);
  expect(stream.text('等待首帧')).toBe(false);
  packet(1);
  packet(2, 10_000_000);
  decoders[1].paint(10_000_000);
  vi.advanceTimersByTime(4000);
  packet(3, 10_100_000);
  decoders[1].paint(10_100_000);
  expect(probes()[1]).toEqual({ type: 'videoProbe', count: 4, displayVersion: 2, id: 2 });
  current(probes()[0]);
  expect(stream.text('旧回复')).toBe(false);
  stream.close();
  vi.advanceTimersByTime(5000);
  expect(probes()).toHaveLength(2);
});

it.each([['ack-v1', 'unknown'], ['unknown', 'probe-v1']])('没有同时协商两项能力时不探测 %s %s', async (flow, sync) => {
  const { probes, result } = openSyncingStream(flow, sync);
  vi.advanceTimersByTime(1500);
  expect(probes()).toHaveLength(0);
  expect(await result).toBe(1006);
});

it('静止无帧不误报，切换显示代后首帧使用新的时间基准', () => {
  const { stream, frame, events, socket, display, packet } = openTimedStream();
  vi.advanceTimersByTime(60_000);
  frame(70_000_000);
  vi.advanceTimersByTime(5000);
  display(2);
  packet(1);
  frame(70_100_000, 2);
  expect(events.onFrame).toHaveBeenLastCalledWith(undefined);
  expect(events.onLag).not.toHaveBeenCalled();
  expect(socket.close).not.toHaveBeenCalled();
  expect(stream.text('新画面')).toBe(true);
  stream.close();
});

it('输出时间戳无效、重复或重新开始时不误判为延迟', () => {
  const { stream, frame, events, decoders, socket } = openTimedStream();
  vi.advanceTimersByTime(5000);
  frame(10_000_000);
  decoders[0].paint(Number.NaN);
  decoders[0].paint();
  frame(100_000);
  vi.advanceTimersByTime(20);
  frame(120_000);
  vi.advanceTimersByTime(2000);
  expect(events.onLag).not.toHaveBeenCalled();
  expect(socket.close).not.toHaveBeenCalled();
  stream.close();
});

it('旋转后拒绝旧帧与旧手势，未收到新首帧时交给重连流程', async () => {
  const { stream, result, events, decoders, display, socket } = openStream();
  decoders[0].paint();
  stream.touch('down', 1, 100, 100);
  display(2);
  decoders[0].paint();
  stream.touch('up', 1, 100, 100);
  expect(events.onFrame).toHaveBeenCalledOnce();
  expect(stream.text('等待画面')).toBe(false);
  expect(socket.send).toHaveBeenCalledTimes(2);
  vi.advanceTimersByTime(16_000);
  expect(socket.close).toHaveBeenCalledOnce();
  expect(await result).toBe(1006);
});

it('已收到后续压缩帧但解码器停止输出时自动重连', async () => {
  const { result, decoders, packet, socket } = openStream();
  decoders[0].paint();
  for (let i = 0; i < 6; i++) {
    packet(3);
    vi.advanceTimersByTime(1000);
  }
  expect(socket.close).toHaveBeenCalledOnce();
  expect(await result).toBe(1006);
});

function openBackloggedStream() {
  const state = openStream();
  const decoder = state.decoders[0];
  decoder.paint();
  decoder.decodeQueueSize = 31;
  for (let timestamp = 32; timestamp <= 40; timestamp++) state.packet(3, timestamp);
  return { ...state, decoder };
}

it('已出画后短时突发的增量帧等待 dequeue，再按原序送入解码器', () => {
  const { stream, decoder, socket, events } = openBackloggedStream();
  expect(socket.close).not.toHaveBeenCalled();
  expect(decoder.decode).toHaveBeenCalledOnce();
  decoder.dequeue();
  expect(decoder.decode.mock.calls.map(([frame]) => frame.chunk.timestamp))
    .toEqual([0, 32, 33, 34, 35, 36, 37, 38, 39, 40]);
  decoder.paint();
  vi.advanceTimersByTime(5000);
  expect(events.onFrame).toHaveBeenCalledTimes(2);
  expect(socket.close).not.toHaveBeenCalled();
  stream.close();
});

it('积压时新关键帧替换旧队列，迟到的 dequeue 不会送入旧增量帧', () => {
  const { stream, decoder, decoders, packet, socket } = openBackloggedStream();
  packet(2, 41);
  expect(decoder.close).toHaveBeenCalledOnce();
  decoder.dequeue();
  expect(decoder.decode).toHaveBeenCalledOnce();
  const fresh = decoders[1];
  fresh.dequeue();
  expect(fresh.decode).toHaveBeenCalledOnce();
  expect(fresh.decode.mock.calls[0][0].chunk).toMatchObject({ type: 'key', timestamp: 41 });
  fresh.paint();
  expect(socket.close).not.toHaveBeenCalled();
  stream.close();
});

it('关闭积压的流后，迟到的 dequeue 不再触发解码或重连', async () => {
  const { stream, decoder, decoders, result, socket } = openBackloggedStream();
  stream.close();
  decoder.dequeue();
  vi.advanceTimersByTime(5000);
  expect(decoder.decode).toHaveBeenCalledOnce();
  expect(decoders).toHaveLength(1);
  expect(socket.close).toHaveBeenCalledOnce();
  expect(await result).toBe(1000);
});

it('解码队列持续堵塞四秒会重连，新增积压不能延长等待时间', async () => {
  const { result, socket, packet } = openBackloggedStream();
  vi.advanceTimersByTime(3999);
  packet(3, 41);
  expect(socket.close).not.toHaveBeenCalled();
  vi.advanceTimersByTime(1);
  expect(socket.close).toHaveBeenCalledOnce();
  expect(await result).toBe(1006);
});

it.each([
  { limit: '120 帧', count: 120, size: 4 },
  { limit: '8 MiB', count: 4, size: 2 << 20 },
])('积压超过 $limit 时立即重连', async ({ count, size }) => {
  const { result, socket, packet, decoders } = openStream();
  decoders[0].paint();
  decoders[0].decodeQueueSize = 31;
  for (let i = 1; i <= count; i++) packet(3, i, size);
  expect(socket.close).not.toHaveBeenCalled();
  packet(3, count + 1);
  expect(socket.close).toHaveBeenCalledOnce();
  expect(await result).toBe(1006);
});

it('首帧解码异常只尝试一次软件解码并补回关键帧，忽略旧解码器回调', async () => {
  const { stream, result, decoders, packet, events } = openStream();
  packet(3);
  decoders[0].callbacks.error(new DOMException());
  expect(decoders[1].configure).toHaveBeenCalledWith(expect.objectContaining({ hardwareAcceleration: 'prefer-software' }));
  expect(decoders[1].decode.mock.calls).toEqual(decoders[0].decode.mock.calls);
  decoders[0].paint();
  decoders[0].callbacks.error(new DOMException());
  expect(events.onFrame).not.toHaveBeenCalled();
  decoders[1].paint();
  expect(events.onFrame).toHaveBeenCalledOnce();
  stream.close();
  expect(await result).toBe(1000);
});

function View({ agent }: Pick<Parameters<typeof useRemoteInput>[0], 'agent'>) {
  const viewport = useRef<HTMLDivElement>(null);
  const keyboardInputRef = useRef<HTMLInputElement>(null);
  const input = useRemoteInput({ enabled: true, viewport, keyboardInputRef, agent, runtime: { current: undefined }, onNavigate: vi.fn() });
  return <div ref={viewport} {...input.pointerProps} />;
}

function tapStream() {
  const state = openStream(0, undefined, undefined, 'tap-v1');
  state.decoders[0].paint(0);
  const inputs = () => state.socket.send.mock.calls.slice(1).map(([raw]) => JSON.parse(raw));
  return { ...state, inputs };
}

it.each(['touch', 'mouse'])('%s 短按只在抬起时发送一次 tap，捕获丢失不补发', pointerType => {
  const { stream, host, inputs, events } = tapStream();
  const view = render(<View agent={{ current: stream }} />);
  const node = view.container.firstElementChild as HTMLElement;
  node.append(host);
  node.setPointerCapture = vi.fn();
  const event = { pointerType, pointerId: 8, button: 0, clientX: 100, clientY: 400 };
  fireEvent.pointerDown(node, event);
  vi.advanceTimersByTime(105);
  expect(inputs()).toEqual([]);
  fireEvent.pointerUp(node, event);
  fireEvent.lostPointerCapture(node, event);
  vi.advanceTimersByTime(500);
  expect(inputs()).toEqual([{ type: 'touch', phase: 'tap', x: .25, y: .5, displayVersion: 1, seq: 1 }]);
  expect(events.onInput).toHaveBeenCalledOnce();
  view.unmount();
  stream.close();
});

it('短按容许原点两像素半径内抖动，连续小步拖动不会累计放宽', () => {
  const { stream, inputs } = tapStream();
  stream.touch('down', 1, 100, 400);
  stream.touch('move', 1, 101, 399);
  stream.touch('move', 1, 98, 400);
  expect(inputs()).toHaveLength(0);
  stream.touch('up', 1, 100.5, 401.5);
  expect(inputs()).toMatchObject([{ phase: 'tap', x: .25, y: .5 }]);
  stream.touch('down', 2, 100, 400);
  stream.touch('move', 2, 101, 401);
  stream.touch('move', 2, 101.5, 401.5);
  expect(inputs().at(-1)).toMatchObject({ phase: 'down', x: .25, y: .5 });
  stream.touch('up', 2, 100, 400);
  expect(inputs().map(x => x.phase)).toEqual(['tap', 'down', 'move', 'up']);
  stream.close();
});

it('开始移动时立即发送原始按下点，合并移动并在抬起前送出最终坐标', () => {
  const { stream, inputs } = tapStream();
  stream.touch('down', 1, 50, 100);
  stream.touch('move', 1, 50, 240);
  expect(inputs()).toMatchObject([{ phase: 'down', x: .125, y: .125, seq: 1 }]);
  stream.touch('move', 1, 50, 400);
  stream.touch('up', 1, 50, 100);
  vi.advanceTimersByTime(500);
  expect(inputs()).toMatchObject([{ phase: 'down' }, { phase: 'move', y: .5, seq: 2 }, { phase: 'up', seq: 3 }]);
  stream.touch('down', 2, 50, 100);
  stream.touch('up', 2, 50, 400);
  expect(inputs().slice(-2)).toMatchObject([{ phase: 'down', y: .125 }, { phase: 'up', y: .5 }]);
  stream.close();
});

it('长按达到窗口时发出 down，松手和取消保持原手势语义', () => {
  const { stream, inputs } = tapStream();
  stream.touch('down', 1, 50, 100);
  vi.advanceTimersByTime(149);
  expect(inputs()).toHaveLength(0);
  vi.advanceTimersByTime(1);
  expect(inputs()).toMatchObject([{ phase: 'down' }]);
  vi.advanceTimersByTime(800);
  stream.touch('up', 1, 50, 100);
  stream.touch('down', 1, 50, 100);
  vi.advanceTimersByTime(250);
  stream.cancel();
  expect(inputs().map(x => x.phase)).toEqual(['down', 'up', 'down', 'cancel']);
  stream.close();
});

it('按键和文字均不能越过先前的按下或未发出的移动', () => {
  const { stream, inputs } = tapStream();
  stream.touch('down', 1, 50, 100);
  stream.key('back');
  stream.touch('move', 1, 50, 400);
  expect(stream.text('文字')).toBe(true);
  stream.touch('up', 1, 50, 400);
  stream.touch('down', 1, 50, 100);
  expect(stream.text('后续')).toBe(true);
  stream.touch('up', 1, 50, 100);
  vi.advanceTimersByTime(500);
  expect(inputs().map(x => x.phase ?? x.type)).toEqual(['down', 'key', 'move', 'text', 'up', 'down', 'text', 'up']);
  expect(inputs().map(x => x.seq)).toEqual([1, 2, 3, 4, 5, 6, 7, 8]);
  stream.close();
});

it.each(['blur', 'pagehide', 'cancel', 'close', 'disconnect', 'rotation', 'lag', 'outside'])(
  '%s 后不发送尚未开始的触控，旧抬手与定时器均失效', cause => {
    const { stream, socket, display, decoders, packet, inputs } = tapStream();
    vi.advanceTimersByTime(4000);
    stream.touch('down', 1, 50, 100);
    switch (cause) {
      case 'blur': case 'pagehide': window.dispatchEvent(new Event(cause)); break;
      case 'cancel': stream.cancel(); break;
      case 'close': stream.close(); break;
      case 'disconnect': socket.onclose?.({ code: 1006 }); break;
      case 'rotation': display(2); packet(1); packet(2); decoders[1].paint(); break;
      case 'lag': packet(3, 1000); decoders[0].paint(1000); break;
      case 'outside': stream.touch('up', 1, -50, 100); break;
    }
    stream.touch('up', 1, 50, 100);
    vi.advanceTimersByTime(500);
    expect(inputs()).toEqual([]);
    stream.close();
  },
);

it('换代重新协商，未知能力和滚轮仍立即发出 down', () => {
  const { stream, display, decoders, packet, inputs } = tapStream();
  stream.touch('down', -1, 50, 100);
  expect(inputs()).toMatchObject([{ phase: 'down' }]);
  stream.cancel();
  display(2, undefined, 'future');
  packet(1); packet(2); decoders[1].paint();
  stream.touch('down', 1, 50, 100);
  expect(inputs().at(-1)).toMatchObject({ phase: 'down', displayVersion: 2 });
  stream.touch('up', 1, 50, 100);
  expect(inputs().at(-1)).toMatchObject({ phase: 'up', displayVersion: 2 });
  stream.close();
});

it.each(['tap', 'drag', 'hold', 'keyboard'])('发送 %s 失败后不重放触控或后续输入', async cause => {
  const { stream, socket, result, events } = tapStream();
  stream.touch('down', 1, 50, 100);
  socket.send.mockClear().mockImplementationOnce(() => { throw new Error(); });
  if (cause === 'tap') stream.touch('up', 1, 50, 100);
  if (cause === 'drag') stream.touch('move', 1, 50, 200);
  if (cause === 'keyboard') expect(stream.text('后续')).toBe(false);
  vi.advanceTimersByTime(500);
  expect(await result).toBe(1006);
  expect(socket.send).toHaveBeenCalledOnce();
  expect(events.onInput).not.toHaveBeenCalled();
});

it('高刷屏移动合并，保留最后坐标和抬手，取消后不补发旧坐标', () => {
  const { stream, socket, decoders } = openStream();
  decoders[0].paint();
  stream.touch('down', 1, 50, 10);
  for (let i = 1; i <= 240; i++) {
    stream.touch('move', 1, 50, 10 + i);
    vi.advanceTimersByTime(4);
  }
  stream.touch('up', 1, 50, 250);
  const messages = socket.send.mock.calls.slice(1).map(([raw]) => JSON.parse(raw));
  expect(messages.length).toBeLessThan(80);
  expect(messages[0].phase).toEqual('down');
  expect(messages.at(-1)).toMatchObject({ phase: 'up', y: 250 / 800, seq: messages.length });
  stream.touch('down', 2, 50, 50);
  stream.touch('move', 2, 50, 60);
  stream.touch('move', 2, 50, 70);
  stream.cancel();
  vi.advanceTimersByTime(100);
  expect(JSON.parse(socket.send.mock.calls.at(-1)![0]).phase).toBe('cancel');
  stream.close();
});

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

it('关闭时未响应的心跳不会遗留等待计时器', async () => {
  vi.stubGlobal('WebSocket', Socket);
  vi.stubGlobal('VideoDecoder', class {});
  vi.stubGlobal('fetch', vi.fn((url: string) => url.endsWith('/release')
    ? Promise.resolve(Response.json({}))
    : new Promise<Response>(() => {})));
  const view = render(<DeviceControlDialog rootPath="" open target={{ deviceSerial: 'TEST01' }}
    sessionOverride={session} onClose={() => {}} />);
  await waitFor(() => expect(Socket.all).toHaveLength(1));
  vi.useFakeTimers();
  await act(async () => { vi.advanceTimersByTime(20_000); });
  expect(vi.getTimerCount()).toBeGreaterThan(0);
  view.unmount();
  await act(async () => { await Promise.resolve(); });
  expect(vi.getTimerCount()).toBe(0);
});

it('终止错误立即释放租约，用户重试仅普通申请，不复用上次强抢', async () => {
  vi.stubGlobal('WebSocket', Socket);
  vi.stubGlobal('VideoDecoder', class {});
  const events: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/session')) {
      events.push(JSON.parse(String(init.body)).force ? 'forced' : 'open');
      if (events.length === 1) return Response.json({ detail: { code: 'DEVICE_CONTROL_OCCUPIED' } }, { status: 409 });
      return Response.json(session);
    }
    events.push(url.split('/').pop()!);
    return Response.json({});
  }));
  const view = render(<DeviceControlDialog rootPath="" open target={{ deviceSerial: 'TEST01' }} onClose={() => {}} />);
  const user = userEvent.setup({ delay: null });
  await user.click(await screen.findByRole('button', { name: '强行抢占' }));
  await waitFor(() => expect(Socket.all).toHaveLength(1));
  await act(async () => Socket.all[0].onclose?.({ code: 4004 }));
  expect(events).toEqual(['open', 'forced', 'release']);
  await user.click(await screen.findByRole('button', { name: '重新连接' }));
  await waitFor(() => expect(Socket.all).toHaveLength(2));
  expect(events).toEqual(['open', 'forced', 'release', 'open']);
  view.unmount();
  expect(events).toEqual(['open', 'forced', 'release', 'open', 'release']);
});

it('等待操控授权时关闭，迟到的授权仍会释放且不会连接设备', async () => {
  let grant!: (response: Response) => void;
  const fetcher = vi.fn((url: string) => url.endsWith('/session')
    ? new Promise<Response>(resolve => { grant = resolve; }) : Promise.resolve(Response.json({})));
  vi.stubGlobal('fetch', fetcher);
  vi.stubGlobal('WebSocket', Socket);
  const view = render(<DeviceControlDialog rootPath="" open target={{ deviceSerial: 'TEST01' }} onClose={() => {}} />);
  await waitFor(() => expect(fetcher).toHaveBeenCalledOnce());
  view.unmount();
  await act(async () => grant(Response.json(session)));
  await waitFor(() => expect(fetcher.mock.calls.at(-1)?.[0]).toMatch(/\/release$/));
  expect(Socket.all).toHaveLength(0);
});

it('页面缓存恢复后不能继续显示可操控，普通重新申请前旧连接已关闭', async () => {
  vi.stubGlobal('WebSocket', Socket);
  vi.stubGlobal('VideoDecoder', class {});
  const fetcher = vi.fn(async () => Response.json({}));
  vi.stubGlobal('fetch', fetcher);
  const view = render(<DeviceControlDialog rootPath="" open target={{ deviceSerial: 'TEST01' }}
    sessionOverride={session} onClose={() => {}} />);
  await waitFor(() => expect(Socket.all).toHaveLength(1));
  act(() => {
    window.dispatchEvent(new Event('pagehide'));
    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
  });
  await screen.findByText('页面恢复后需要重新连接。');
  expect(Socket.all[0].close).toHaveBeenCalledOnce();
  expect(screen.getByRole('button', { name: '主页' })).toBeDisabled();
  view.unmount();
  expect(fetcher).toHaveBeenCalledOnce();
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
  // A read-only input is still enabled. Do not type before the first paint.
  await screen.findByText('已连接');
  expect(screen.getByLabelText('手机键盘输入')).not.toHaveAttribute('readonly');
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
  const user = userEvent.setup({ delay: null });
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
  const user = userEvent.setup({ delay: null });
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

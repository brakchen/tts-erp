import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { DirectVideo } from './DirectVideo';

const media = 'm=application 9 UDP/DTLS/SCTP webrtc-datachannel';
const host = 'a=candidate:1375971100 1 udp 2130706431 192.168.1.13 51234 typ host ufrag abcdefgh generation 0';
const answer = [
  'v=0', 'o=- 6331 1771 IN IP4 0.0.0.0', 's=-', 't=0 0',
  'a=msid-semantic:WMS *',
  'a=fingerprint:sha-256 ' + 'A9:'.repeat(31) + 'CD',
  'a=ice-lite', 'a=extmap-allow-mixed', 'a=group:BUNDLE 0', media, 'c=IN IP4 0.0.0.0',
  'a=setup:active', 'a=mid:0', 'a=sendrecv', 'a=sctp-port:5000', 'a=max-message-size:16384',
  'a=ice-ufrag:abcdefgh', 'a=ice-pwd:abcdefghijklmnopqrstuvwx', host, host.replace(' 1 udp', ' 2 udp'),
  'a=end-of-candidates', '',
].join('\r\n');
const offer = 'v=0\r\n' + media + '\r\n';

function setup(local = offer) {
  const channel = {
    close: vi.fn(), send: vi.fn(), binaryType: '',
    onopen: null as null | (() => void),
    onmessage: null as null | ((event: { data: unknown }) => void),
    onclose: null as null | (() => void),
    onerror: null as null | (() => void),
  };
  const pc = {
    createOffer: vi.fn().mockResolvedValue({ type: 'offer', sdp: local }),
    setLocalDescription: vi.fn().mockResolvedValue(undefined),
    localDescription: { type: 'offer', sdp: local + host.replace('192.168.1.13', 'device.local') },
    iceGatheringState: 'complete',
    onicecandidate: null as null | (() => void),
    createDataChannel: vi.fn().mockReturnValue(channel),
    setRemoteDescription: vi.fn().mockResolvedValue(undefined),
    close: vi.fn(),
    connectionState: 'new',
    onconnectionstatechange: null as null | (() => void),
  };
  const peer = vi.fn(function () { return pc; });
  vi.stubGlobal('RTCPeerConnection', peer);
  const send = vi.fn(), packet = vi.fn(), lost = vi.fn();
  const direct = new DirectVideo(send, packet, lost);
  direct.start();
  const deliver = (data: unknown) => channel.onmessage?.({ data });
  const bytes = (...payload: number[]) => deliver(new Uint8Array(payload).buffer);
  return { direct, peer, pc, channel, send, packet, lost, deliver, bytes };
}

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

it('只发无本机候选的初始 SDP，只创建一个有序可靠接收通道，静止时保持连接', async () => {
  const { direct, peer, pc, channel, send, packet, lost, bytes } = setup();
  direct.start();
  await vi.advanceTimersByTimeAsync(1);
  expect(peer).toHaveBeenCalledExactlyOnceWith({ iceServers: [] });
  expect(pc.createDataChannel).toHaveBeenCalledExactlyOnceWith('erp-video-v1', { ordered: true });
  expect(channel.binaryType).toBe('arraybuffer');
  expect(send).toHaveBeenCalledExactlyOnceWith(offer);
  direct.answer(answer);
  direct.answer(answer);
  expect(pc.setRemoteDescription).toHaveBeenCalledExactlyOnceWith({ type: 'answer', sdp: answer });
  channel.onopen?.();
  await vi.advanceTimersByTimeAsync(60_000);
  expect(pc.close).not.toHaveBeenCalled();
  bytes(0, 2, 3);
  bytes(0, 4);
  expect(packet).not.toHaveBeenCalled();
  bytes(1, 5);
  bytes(1, 6, 7);
  expect(packet.mock.calls).toEqual([[new Uint8Array([2, 3, 4, 5])], [new Uint8Array([6, 7])]]);
  expect(channel.send).not.toHaveBeenCalled();
  direct.close();
  direct.close();
  expect(channel.close).toHaveBeenCalledOnce();
  expect(pc.close).toHaveBeenCalledOnce();
  expect(lost).not.toHaveBeenCalled();
});

it.each([offer + host, 'x'.repeat(4097)])('拒绝泄露候选或超长的本地描述 %#', async local => {
  const { send, pc, lost } = setup(local);
  await vi.advanceTimersByTimeAsync(1);
  expect(send).not.toHaveBeenCalled();
  expect(pc.close).toHaveBeenCalledOnce();
  expect(lost).not.toHaveBeenCalled();
});

it('握手期间仅披露一条重写后的局域网主机候选，接受完整 ICE 应答', async () => {
  const { direct, pc, send } = setup();
  pc.iceGatheringState = 'gathering';
  await vi.advanceTimersByTimeAsync(200);
  expect(send).not.toHaveBeenCalled();
  pc.localDescription.sdp += '\r\n' + [
    host.replace('192.168.1.13', '203.0.113.1'),
    host.replace('192.168.1.13', '192.168.1.0'),
    host.replace('192.168.1.13', '192.168.1.255'),
    host.replace('51234', '32767'),
    host.replace('51234', '65789'),
    host.replace(' 1 udp', ' 2 udp'),
    host.replace('udp', 'tcp'),
    host.replace('typ host', 'typ srflx'),
    host + ' network-cost 999',
    host.replace('192.168.1.13', '10.0.1.1'),
  ].join('\r\n');
  pc.onicecandidate?.();
  await vi.advanceTimersByTimeAsync(1);
  expect(send).toHaveBeenCalledExactlyOnceWith(offer + 'a=candidate:1 1 UDP 2130706431 192.168.1.13 51234 typ host\r\n');
  direct.answer(answer.replace('a=ice-lite\r\n', ''));
  expect(pc.setRemoteDescription).toHaveBeenCalledOnce();
  direct.close();
});

it('等待 600ms 未发现合适的本地地址时回退到无候选方式，取消时不发送', async () => {
  const a = setup(), b = setup();
  a.pc.iceGatheringState = b.pc.iceGatheringState = 'gathering';
  await vi.advanceTimersByTimeAsync(599);
  b.direct.close();
  expect(a.send).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(1);
  expect(a.send).toHaveBeenCalledExactlyOnceWith(offer);
  expect(b.send).not.toHaveBeenCalled();
  expect(b.pc.onicecandidate).toBeNull();
  a.direct.answer(answer);
  expect(a.pc.setRemoteDescription).toHaveBeenCalledOnce();
  a.direct.close();
});

it.each(['10.0.0.7', '172.16.0.1', '172.31.255.254'])('接受私有 IPv4 地址 %s', async ip => {
  const { direct, pc } = setup();
  await vi.advanceTimersByTimeAsync(1);
  direct.answer(answer.replaceAll('192.168.1.13', ip));
  expect(pc.setRemoteDescription).toHaveBeenCalledOnce();
  direct.close();
});

it.each([
  answer.replace('192.168.1.13', '172.32.1.1'),
  answer.replace('192.168.1.13', '192.168.1.14'),
  answer.replace('192.168.1.13', '127.0.0.1'),
  answer.replace('192.168.1.13', '192.168.1.256'),
  answer.replace('192.168.1.13', '010.0.0.1'),
  answer.replace('192.168.1.13', 'device.local'),
  answer.replace(' udp ', ' tcp '),
  answer.replace(' host ', ' relay '),
  answer.replace('c=IN IP4 0.0.0.0', 'c=IN IP4 203.0.113.1'),
  answer.replace('a=ice-lite\r\n', ''),
  answer.replace('typ host', 'typ host raddr 203.0.113.1 rport 1'),
  answer.replace(/a=candidate:.*\r\n/g, ''),
  answer + 'a=remote-candidates:1 203.0.113.1 3478\r\n',
  answer + 'm=video 9 UDP/TLS/RTP/SAVPF 96\r\n',
  answer + media + '\r\n',
  answer + ' '.repeat(4096),
])('在设置远端描述前拒绝不合规的应答 %#', async sdp => {
  const { direct, pc, lost } = setup();
  await vi.advanceTimersByTimeAsync(1);
  direct.answer(sdp);
  expect(pc.setRemoteDescription).not.toHaveBeenCalled();
  expect(pc.close).toHaveBeenCalledOnce();
  expect(lost).not.toHaveBeenCalled();
});

it('主动取消或握手超时后忽略迟到的描述与消息', async () => {
  const first = setup();
  first.direct.close();
  const late = setup();
  const message = late.channel.onmessage;
  await vi.advanceTimersByTimeAsync(9000);
  late.direct.answer(answer);
  message?.({ data: new Uint8Array([1, 5]).buffer });
  expect(first.send).not.toHaveBeenCalled();
  expect(first.pc.setLocalDescription).not.toHaveBeenCalled();
  expect(late.pc.setRemoteDescription).not.toHaveBeenCalled();
  expect(late.packet).not.toHaveBeenCalled();
  expect(late.lost).not.toHaveBeenCalled();
});

it('握手被拒或未收到完整视频包前断开均保留中转', async () => {
  const a = setup(), b = setup();
  await vi.advanceTimersByTimeAsync(1);
  a.pc.setRemoteDescription.mockRejectedValueOnce(new Error());
  a.direct.answer(answer);
  b.direct.answer(answer);
  b.bytes(0, 2);
  b.channel.onclose?.();
  await vi.advanceTimersByTimeAsync(1);
  for (const state of [a, b]) {
    expect(state.pc.close).toHaveBeenCalledOnce();
    expect(state.lost).not.toHaveBeenCalled();
  }
});

it.each(['text', new ArrayBuffer(0), new ArrayBuffer(1), new ArrayBuffer(16385), new Uint8Array([2, 0]).buffer])(
  '收到完整视频包后遇到坏分片只通知一次 %#', async data => {
    const { direct, channel, deliver, bytes, packet, lost } = setup();
    await vi.advanceTimersByTimeAsync(1);
    direct.answer(answer);
    const disconnect = channel.onclose;
    bytes(1, 1);
    deliver(data);
    disconnect?.();
    expect(packet).toHaveBeenCalledOnce();
    expect(lost).toHaveBeenCalledOnce();
  },
);

it('允许完整 4MiB 包，超出一字节立即终止', async () => {
  const { direct, deliver, packet, lost } = setup();
  await vi.advanceTimersByTimeAsync(1);
  direct.answer(answer);
  const fragment = new ArrayBuffer(16384);
  for (const length of [256, 257]) {
    for (let i = 0; i < 256; i++) deliver(fragment);
    const tail = new Uint8Array(length + 1);
    tail[0] = 1;
    deliver(tail.buffer);
  }
  expect(packet).toHaveBeenCalledOnce();
  expect(packet.mock.calls[0][0].length).toBe(4 << 20);
  expect(lost).toHaveBeenCalledOnce();
});

it('接收后网络断开，通道和连接的重复通知只计一次', async () => {
  const { direct, pc, channel, bytes, lost } = setup();
  await vi.advanceTimersByTimeAsync(1);
  direct.answer(answer);
  bytes(1, 1);
  const disconnect = channel.onclose;
  pc.connectionState = 'disconnected';
  pc.onconnectionstatechange?.();
  disconnect?.();
  expect(lost).toHaveBeenCalledOnce();
});

import type { AgentSession } from './websocket-adb';
import { textChunks, type AgentKey } from './keyboard';
import { AgentVideo, type Display } from './AgentVideo';
import { DirectVideo } from './DirectVideo';

export interface AgentStreamEvents {
  onDisplay?: (width: number, height: number, flowControl: boolean) => void;
  onBytes?: (bytes: number) => void;
  onFrame?: (extraDelayMs?: number) => void;
  onLag?: () => void;
  allowDirect?: boolean;
  onDirect?: () => void;
  onInput?: () => void;
}

type Point = { x: number; y: number };
const TAP_MS = 150;
const TAP_RADIUS_CSS_PX = 2;
type Pointer = { id: number; point: Point; held?: { origin: Point; timer: ReturnType<typeof setTimeout>; deadline: number } };
export function contentPoint(box: DOMRect, w: number, h: number, x: number, y: number): Point | undefined {
  const scale = Math.min(box.width / w, box.height / h);
  if (!(scale > 0)) return;
  const u = (x - box.left - (box.width - w * scale) / 2) / (w * scale);
  const v = (y - box.top - (box.height - h * scale) / 2) / (h * scale);
  if (u >= 0 && u <= 1 && v >= 0 && v <= 1) return { x: u, y: v };
}

export const terminal: Record<number, string> = {
  4001: '设备已被其他会话接管', 4003: '会话授权失效', 4008: '操控租约已到期',
  4004: '远控通道已关闭。请确认设备助手和手机均在线、网络可用，再重新连接。',
  4010: '无法解码设备画面，请使用支持 WebCodecs 的新版 Chrome 或 Edge 打开 HTTPS 页面。',
};

export class AgentStream {
  private socket?: WebSocket;
  private meta?: Display;
  private onInput?: () => void;
  private seq = 0;
  private pointer?: Pointer;
  private pendingMove?: ReturnType<typeof setTimeout>;
  private finish?: (code: number) => void;
  private canvas = document.createElement('canvas');
  private visible = false;

  run(session: AgentSession, node: HTMLElement, started: () => void, events: AgentStreamEvents = {}): Promise<number> {
    if (typeof VideoDecoder === 'undefined') return Promise.resolve(4010);
    const ws = new WebSocket(session.gatewayUrl);
    this.socket = ws;
    this.onInput = events.onInput;
    ws.binaryType = 'arraybuffer';
    this.canvas.style.cssText = 'width:100%;height:100%;object-fit:contain;display:block;pointer-events:none';
    node.replaceChildren(this.canvas);
    window.addEventListener('blur', this.cancel);
    const hide = () => { if (this.pointer?.held) this.cancel(); };
    const visibility = () => { if (document.hidden) hide(); };
    window.addEventListener('pagehide', hide);
    document.addEventListener('visibilitychange', visibility);
    return new Promise(resolve => {
      let video: AgentVideo | undefined;
      let peer: DirectVideo | undefined;
      let direct = false;
      let receivedFrames = 0;
      let probeId = 0;
      let nextProbe = 0;
      let probeTimer: ReturnType<typeof setTimeout> | undefined;
      let acceptCurrent: ((message: Record<string, unknown>) => void) | undefined;
      const stopProbes = () => {
        clearTimeout(probeTimer);
        probeTimer = undefined;
        acceptCurrent = undefined;
      };
      const timeout = () => this.finish?.(1006);
      let timer = setTimeout(timeout, 16000);
      this.finish = code => {
        this.finish = undefined;
        clearTimeout(timer);
        stopProbes();
        peer?.close();
        peer = undefined;
        window.removeEventListener('blur', this.cancel);
        window.removeEventListener('pagehide', hide);
        document.removeEventListener('visibilitychange', visibility);
        this.onInput = undefined;
        this.cancel();
        this.visible = false;
        this.meta = undefined;
        this.socket = undefined;
        ws.onmessage = ws.onopen = ws.onclose = ws.onerror = null;
        ws.close();
        video?.close();
        this.canvas.remove();
        resolve(code);
      };
      ws.onopen = () => {
        try { ws.send(JSON.stringify({ type: 'attach', ticket: session.ticket })); }
        catch { this.finish?.(1006); }
      };
      ws.onclose = event => this.finish?.(event.code);
      ws.onerror = hide;
      ws.onmessage = event => {
        try {
          if (typeof event.data === 'string') {
            if (event.data.length > 8192) throw new Error();
            const message = JSON.parse(event.data);
            if (message.type === 'rtcAnswer') {
              if (typeof message.sdp === 'string') peer?.answer(message.sdp);
              return;
            }
            if (message.type === 'videoCurrent') {
              acceptCurrent?.(message);
              return;
            }
            const meta: Display = message;
            if (meta.type !== 'meta' || !/^avc1\.[0-9a-f]{6}$/i.test(meta.codec)
              || ![meta.width, meta.height].every(v => Number.isInteger(v) && v > 0 && v <= 1024)
              || ![0, 90, 180, 270].includes(meta.rotation) || !Number.isSafeInteger(meta.displayVersion)
              || meta.displayVersion <= (this.meta?.displayVersion ?? 0)) throw new Error();
            // The agent released the old touch before changing displayVersion.
            // Never send a queued move or cancel to the retired display.
            this.clearPointer();
            stopProbes();
            peer?.close();
            peer = undefined;
            direct = false;
            if (this.meta) {
              clearTimeout(timer);
              timer = setTimeout(timeout, 6000);
            }
            this.visible = false;
            video?.close();
            this.meta = meta;
            this.canvas.width = meta.width;
            this.canvas.height = meta.height;
            const context = this.canvas.getContext('2d');
            if (!context) throw new Error();
            // scrcpy PTS is in microseconds on the phone's clock. The smallest
            // observed offset gives a baseline per display, not absolute RTT.
            let baseline = Infinity;
            let previous = -1;
            let syncing = false;
            const canProbe = meta.flowControl === 'ack-v1' && meta.frameSync === 'probe-v1';
            const resume = () => {
              syncing = false;
              this.visible = true;
              stopProbes();
              clearTimeout(timer);
              started();
            };
            // A static final frame may never be followed by a fresher PTS.
            // Ask the gateway to confirm the exact painted tail is current.
            // Never extend the sync deadline or infer freshness from silence.
            const probe = () => {
              probeTimer = undefined;
              if (!syncing || !video?.caughtUp || !receivedFrames) return;
              const now = performance.now();
              if (now < nextProbe) {
                probeTimer = setTimeout(probe, Math.ceil(nextProbe - now));
                return;
              }
              const id = ++probeId;
              const count = receivedFrames;
              const displayVersion = meta.displayVersion;
              try { ws.send(JSON.stringify({ type: 'videoProbe', id, count, displayVersion })); }
              catch { this.finish?.(1006); return; }
              nextProbe = now + 500;
              acceptCurrent = reply => {
                if (reply.id === id && reply.count === count && reply.displayVersion === displayVersion &&
                    this.meta === meta && receivedFrames === count && video?.caughtUp && performance.now() - now < 500) {
                  resume();
                }
              };
              probeTimer = setTimeout(probe, 500);
            };
            const decoder = () => new AgentVideo(meta, context, timestamp => {
              acceptCurrent = undefined;
              let lag: number | undefined;
              if (Number.isSafeInteger(timestamp) && timestamp >= 0 && timestamp !== previous) {
                if (timestamp < previous) baseline = Infinity;
                previous = timestamp;
                const offset = performance.now() - timestamp / 1000;
                const hasBaseline = Number.isFinite(baseline);
                baseline = Math.min(baseline, offset);
                if (hasBaseline) lag = offset - baseline;
              }
              events.onFrame?.(lag);
              if (lag !== undefined) {
                if (this.visible && lag > 3000) {
                  // Never accept a new gesture against a known stale image.
                  // A burst can catch up in place. Otherwise get a fresh
                  // keyframe via the existing leased reconnect path.
                  this.cancel();
                  this.visible = false;
                  syncing = true;
                  events.onLag?.();
                  timer = setTimeout(timeout, canProbe && !direct ? 4500 : 1500);
                }
                if (lag < 1000) syncing = false;
              }
              if (syncing && canProbe && !direct && probeTimer === undefined) probe();
              if (!this.visible && !syncing) resume();
            }, code => this.finish?.(code));
            video = decoder();
            events.onDisplay?.(meta.width, meta.height, meta.flowControl === 'ack-v1');
            if (meta.directVideo === 'rtc-v1' && meta.displayVersion === 1 && events.allowDirect !== false) {
              let config: Uint8Array<ArrayBuffer> | undefined;
              peer = new DirectVideo(
                sdp => { if (this.meta === meta) ws.send(JSON.stringify({ type: 'rtcOffer', sdp })); },
                packet => {
                  if (this.meta !== meta || !video) return;
                  if (packet.length < 13 || ![1, 2, 3].includes(packet[0])) throw new Error();
                  if (!direct) {
                    if (packet[0] === 1) { config = packet; return; }
                    if (packet[0] !== 2 || !config) throw new Error();
                    // A complete independent chain can supersede all relayed
                    // frames. Invalidate pending decoder callbacks and probes.
                    direct = true;
                    video.close();
                    stopProbes();
                    syncing = false;
                    baseline = Infinity;
                    previous = -1;
                    video = decoder();
                    video.push(config);
                    events.onBytes?.(config.length);
                    events.onDirect?.();
                  }
                  events.onBytes?.(packet.length);
                  video.push(packet);
                },
                () => { if (this.meta === meta) this.finish?.(1006); },
              );
              peer.start();
            }
            return;
          }
          const b = new Uint8Array(event.data as ArrayBuffer);
          if (!video || b.length < 13 || b.length > 4194304 || ![1, 2, 3].includes(b[0])) throw new Error();
          // ACK late WSS packets without replaying them over direct video.
          if (!direct) {
            events.onBytes?.(b.length);
            video.push(b);
          }
          // Receipt is independent of rendering, input sequence and rotation.
          // A legacy gateway rejects any message other than an input command.
          if (b[0] !== 1 && this.meta?.flowControl === 'ack-v1') {
            try { ws.send(JSON.stringify({ type: 'videoAck', count: ++receivedFrames })); }
            catch { this.finish?.(1006); }
          }
        } catch { this.finish?.(4010); }
      };
    });
  }
  close() { this.finish?.(1000); }
  private send(msg: object) {
    if (this.socket?.readyState !== WebSocket.OPEN || !this.visible) return false;
    try { this.socket.send(JSON.stringify({ ...msg, seq: ++this.seq })); }
    catch { this.finish?.(1006); return false; }
    this.onInput?.();
    return true;
  }
  key(key: AgentKey) {
    if (this.beforeKeyboard()) this.send({ type: 'key', key });
  }
  text(text: string): boolean {
    // The relay ends the session on malformed UTF-16, NUL or queue overflow.
    if (!text || text.includes('\u0000') || /[\uD800-\uDFFF]/u.test(text)) return false;
    const chunks = textChunks(text);
    return chunks.length < 64 && this.beforeKeyboard() && chunks.every(chunk => this.send({ type: 'text', text: chunk }));
  }
  // A key or text must not overtake the touch that preceded it.
  private beforeKeyboard() {
    if (this.meta?.atomicTap !== 'tap-v1') return true;
    if (!this.press()) return false;
    if (this.pendingMove !== undefined) this.flushMove();
    return true;
  }
  private press() {
    const pointer = this.pointer;
    if (!pointer?.held) return true;
    clearTimeout(pointer.held.timer);
    if (!this.send({ type: 'touch', phase: 'down', ...pointer.point, displayVersion: this.meta?.displayVersion })) {
      this.clearPointer();
      return false;
    }
    pointer.held = undefined;
    return this.pointer === pointer;
  }
  private clearPointer() {
    clearTimeout(this.pointer?.held?.timer);
    clearTimeout(this.pendingMove);
    this.pendingMove = undefined;
    this.pointer = undefined;
  }
  cancel = () => {
    const pointer = this.pointer;
    this.clearPointer();
    if (pointer && !pointer.held) this.send({ type: 'touch', phase: 'cancel', ...pointer.point, displayVersion: this.meta?.displayVersion });
  };
  private flushMove = () => {
    clearTimeout(this.pendingMove);
    this.pendingMove = undefined;
    if (this.pointer) this.send({ type: 'touch', phase: 'move', ...this.pointer.point, displayVersion: this.meta?.displayVersion });
  };
  touch(phase: 'down' | 'move' | 'up', id: number, x: number, y: number) {
    const m = this.meta;
    if (!m || !this.visible || (phase === 'down' ? !!this.pointer : this.pointer?.id !== id)) return;
    const point = contentPoint(this.canvas.getBoundingClientRect(), m.width, m.height, x, y);
    if (!point) { if (phase === 'up') this.cancel(); return; }
    // A short stationary tap stays local until release. Otherwise network
    // jitter between separate down and up messages can create a long press.
    if (phase === 'down' && id >= 0 && m.atomicTap === 'tap-v1') {
      const pointer: Pointer = { id, point };
      this.pointer = pointer;
      pointer.held = {
        origin: { x, y },
        deadline: performance.now() + TAP_MS,
        timer: setTimeout(() => {
          if (this.pointer === pointer && this.meta === m) this.press();
        }, TAP_MS),
      };
      return;
    }
    const pointer = this.pointer;
    if (pointer?.held) {
      // Measure in CSS pixels from the original press, never from the last
      // move. Finger jitter is common; a slow drag must still cross the limit.
      const { origin, deadline } = pointer.held;
      if (performance.now() < deadline && Math.hypot(x - origin.x, y - origin.y) <= TAP_RADIUS_CSS_PX) {
        if (phase === 'move') return;
        this.clearPointer();
        this.send({ type: 'touch', phase: 'tap', ...pointer.point, displayVersion: m.displayVersion });
        return;
      }
      if (!this.press()) return;
    }
    if (phase === 'move') {
      // 120+ Hz touchscreens can exceed the relay's 120 input/s limit.
      this.pointer = { id, point };
      this.pendingMove ??= setTimeout(this.flushMove, 16);
      return;
    }
    if (this.pendingMove !== undefined) this.flushMove();
    this.pointer = phase === 'up' ? undefined : { id, point };
    this.send({ type: 'touch', phase, ...point, displayVersion: m.displayVersion });
  }
}

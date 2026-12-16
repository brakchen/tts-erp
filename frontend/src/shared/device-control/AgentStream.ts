import type { AgentSession } from './websocket-adb';
import { textChunks, type AgentKey } from './keyboard';

interface Meta { type: 'meta'; width: number; height: number; rotation: number; codec: string; displayVersion: number }
type Point = { x: number; y: number };
export function contentPoint(box: DOMRect, w: number, h: number, x: number, y: number): Point | undefined {
  const scale = Math.min(box.width / w, box.height / h);
  if (!(scale > 0)) return;
  const u = (x - box.left - (box.width - w * scale) / 2) / (w * scale);
  const v = (y - box.top - (box.height - h * scale) / 2) / (h * scale);
  if (u >= 0 && u <= 1 && v >= 0 && v <= 1) return { x: u, y: v };
}

export const terminal: Record<number, string> = {
  4001: '设备已被其他会话接管', 4003: '会话授权失效', 4004: '设备连接已断开', 4008: '操控租约已到期',
  4010: '无法解码设备画面，请检查浏览器 WebCodecs 支持。',
};

export class AgentStream {
  private socket?: WebSocket;
  private decoder?: VideoDecoder;
  private meta?: Meta;
  private config?: Uint8Array;
  private seq = 0;
  private pointer?: { id: number; point: Point };
  private finish?: (code: number) => void;
  private canvas = document.createElement('canvas');
  private visible = false;

  run(session: AgentSession, node: HTMLElement, started: () => void): Promise<number> {
    if (typeof VideoDecoder === 'undefined') return Promise.resolve(4010);
    const ws = this.socket = new WebSocket(session.gatewayUrl);
    ws.binaryType = 'arraybuffer';
    this.canvas.style.cssText = 'width:100%;height:100%;object-fit:contain;display:block;pointer-events:none';
    node.replaceChildren(this.canvas);
    window.addEventListener('blur', this.cancel);
    return new Promise(resolve => {
      const timer = setTimeout(() => this.finish?.(1006), 16000);
      this.finish = code => {
        this.finish = undefined;
        clearTimeout(timer);
        window.removeEventListener('blur', this.cancel);
        this.cancel();
        ws.onmessage = ws.onopen = ws.onclose = null;
        ws.close();
        if (this.decoder && this.decoder.state !== 'closed') this.decoder.close();
        this.canvas.remove();
        resolve(code);
      };
      ws.onopen = () => ws.send(JSON.stringify({ type: 'attach', ticket: session.ticket }));
      ws.onclose = event => this.finish?.(event.code);
      ws.onmessage = event => {
        try {
          if (typeof event.data === 'string') {
            if (event.data.length > 8192) throw new Error();
            const meta: Meta = JSON.parse(event.data);
            if (meta.type !== 'meta' || !/^avc1\.[0-9a-f]{6}$/i.test(meta.codec)
              || ![meta.width, meta.height].every(v => Number.isInteger(v) && v > 0 && v <= 1024)
              || ![0, 90, 180, 270].includes(meta.rotation) || !Number.isSafeInteger(meta.displayVersion)
              || meta.displayVersion <= (this.meta?.displayVersion ?? 0)) throw new Error();
            this.cancel();
            this.visible = false;
            this.decoder?.close();
            this.meta = meta;
            this.config = undefined;
            this.canvas.width = meta.width;
            this.canvas.height = meta.height;
            const context = this.canvas.getContext('2d');
            if (!context) throw new Error();
            const decoder = this.decoder = new VideoDecoder({
              error: () => { if (this.meta === meta) this.finish?.(4010); },
              output: frame => {
                try {
                  if (this.meta !== meta || !this.finish) return;
                  context.drawImage(frame, 0, 0, meta.width, meta.height);
                  if (!this.visible) { this.visible = true; clearTimeout(timer); started(); }
                } finally { frame.close(); }
              },
            });
            decoder.configure({ codec: meta.codec, optimizeForLatency: true });
            return;
          }
          const b = new Uint8Array(event.data as ArrayBuffer);
          if (!this.decoder || b.length < 13 || b.length > 4194304 || ![1, 2, 3].includes(b[0])) throw new Error();
          const timestamp = Number(new DataView(b.buffer).getBigUint64(1));
          if (!Number.isSafeInteger(timestamp)) throw new Error();
          if (b[0] === 1) { this.config = b.slice(9); return; }
          if (this.decoder.decodeQueueSize > 30) { this.finish?.(1006); return; }
          const key = b[0] === 2;
          if (!this.config) throw new Error();
          const data = key ? new Uint8Array(this.config.length + b.length - 9) : b.subarray(9);
          if (key) { data.set(this.config); data.set(b.subarray(9), this.config.length); }
          this.decoder.decode(new EncodedVideoChunk({ type: key ? 'key' : 'delta', timestamp, data }));
        } catch { this.finish?.(4010); }
      };
    });
  }
  close() { this.finish?.(1000); }
  private send(msg: object) {
    if (this.socket?.readyState === WebSocket.OPEN && this.visible) {
      this.socket.send(JSON.stringify({ ...msg, seq: ++this.seq }));
    }
  }
  key(key: AgentKey) { this.send({ type: 'key', key }); }
  text(text: string) {
    for (const chunk of textChunks(text)) this.send({ type: 'text', text: chunk });
  }
  cancel = () => {
    if (this.pointer) this.send({ type: 'touch', phase: 'cancel', ...this.pointer.point, displayVersion: this.meta?.displayVersion });
    this.pointer = undefined;
  };
  touch(phase: 'down' | 'move' | 'up', id: number, x: number, y: number) {
    const m = this.meta;
    if (!m || !this.visible || (phase === 'down' ? !!this.pointer : this.pointer?.id !== id)) return;
    const point = contentPoint(this.canvas.getBoundingClientRect(), m.width, m.height, x, y);
    if (!point) { if (phase === 'up') this.cancel(); return; }
    this.pointer = phase === 'up' ? undefined : { id, point };
    this.send({ type: 'touch', phase, ...point, displayVersion: m.displayVersion });
  }
}

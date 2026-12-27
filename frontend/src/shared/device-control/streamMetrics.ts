// Count delivered video bytes and completed paints, never infer connectivity
// from a quiet screen. A paint after input is not an Android acknowledgement.
export class StreamMetrics {
  private readonly now: () => number;
  private readonly started: number;
  private previous: number;
  private bytes = 0;
  private frames = 0;
  private pending?: number;
  private nextFrameMs?: number;
  private lastFrame?: number;
  private firstMs?: number;
  private display = '';
  private extraDelayMs?: number;
  private flowControl?: boolean;
  private direct = false;
  private rtt?: number;
  private retries = 0;
  heartbeatFailed = false;

  constructor(now = () => performance.now()) {
    this.now = now;
    this.previous = this.started = now();
  }

  onDisplay = (width: number, height: number, flowControl = false) => {
    this.direct = false;
    this.display = width + ' × ' + height;
    this.flowControl = flowControl;
    this.extraDelayMs = this.lastFrame = undefined;
  };
  onDirect = () => { this.direct = true; };
  onBytes = (size: number) => { this.bytes += size; };
  onInput = () => { this.pending ??= this.now(); };
  onFrame = (extraDelayMs?: number) => {
    this.frames++;
    this.extraDelayMs = extraDelayMs === undefined ? undefined : Math.round(extraDelayMs);
    this.lastFrame = this.now();
    this.firstMs ??= Math.round(this.lastFrame - this.started);
    if (this.pending !== undefined) this.nextFrameMs = Math.round(this.lastFrame - this.pending);
    this.pending = undefined;
  };

  ack(ms: number) {
    this.rtt = Math.round(ms);
    this.heartbeatFailed = false;
  }

  reconnect() {
    this.direct = false;
    this.retries++;
    this.pending = this.lastFrame = undefined;
    this.nextFrameMs = undefined;
    this.display = '';
    this.flowControl = this.extraDelayMs = undefined;
    this.frames = this.bytes = 0;
    this.previous = this.now();
  }

  sample() {
    const now = this.now();
    const elapsed = Math.max(1, now - this.previous);
    const kbps = this.bytes * 8 / elapsed;
    const fps = Math.round(this.frames * 1000 / elapsed);
    this.previous = now;
    this.bytes = this.frames = 0;
    return {
      fps,
      rate: kbps >= 1000 ? (kbps / 1000).toFixed(2) + ' Mbps' : Math.round(kbps) + ' kbps',
      age: this.lastFrame === undefined ? undefined : Math.floor((now - this.lastFrame) / 1000),
      display: this.display, firstMs: this.firstMs, retries: this.retries, nextFrameMs: this.nextFrameMs,
      extraDelayMs: this.extraDelayMs, flowControl: this.flowControl, direct: this.direct,
      rtt: this.heartbeatFailed ? undefined : this.rtt,
      warning: this.heartbeatFailed ? 'ERP 心跳失败，正在重试' :
        this.pending !== undefined && now - this.pending >= 2000 ? '操作后画面未更新，若无响应可重连' : '',
    };
  }
}

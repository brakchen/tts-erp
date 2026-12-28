// One decoder per display generation. The gateway sends Annex B configuration
// separately from the key frame, including after orientation changes.
export interface Display {
  type: 'meta';
  width: number;
  height: number;
  rotation: number;
  codec: string;
  displayVersion: number;
  flowControl?: 'ack-v1';
  frameSync?: 'probe-v1';
  directVideo?: 'rtc-v1';
  atomicTap?: 'tap-v1';
}

// Mobile networks can deliver several seconds of H.264 in one burst.
// Keep the native queue short and bound the extra compressed data separately.
const DECODER_LIMIT = 30;
const PENDING_LIMIT = 120;
const BYTE_LIMIT = 8 << 20;

export class AgentVideo {
  private decoder?: VideoDecoder;
  private config?: Uint8Array;
  private watchdog?: ReturnType<typeof setTimeout>;
  private startup: EncodedVideoChunk[] = [];
  private startupBytes = 0;
  private pending: EncodedVideoChunk[] = [];
  private pendingBytes = 0;
  private rendered = false;
  private software = false;
  private unpainted = 0;
  private latestTimestamp?: number;
  private paintedTimestamp?: number;

  // PTS can repeat. The last frame is only confirmed once the entire
  // surviving decode chain has been painted, including any queued chunks.
  get caughtUp() {
    return this.unpainted === 0 && this.latestTimestamp !== undefined && this.latestTimestamp === this.paintedTimestamp;
  }

  constructor(
    private readonly display: Display,
    private readonly context: CanvasRenderingContext2D,
    private readonly painted: (timestamp: number) => void,
    private readonly stop: (code: number) => void,
  ) {}

  private open() {
    const { codec, width, height } = this.display;
    const decoder: VideoDecoder = new VideoDecoder({
      error: () => { if (decoder === this.decoder) this.recover(); },
      output: frame => {
        try {
          if (decoder !== this.decoder) return;
          this.context.drawImage(frame, 0, 0, width, height);
          this.unpainted--;
          this.paintedTimestamp = frame.timestamp;
          this.rendered = true;
          this.startup = [];
          clearTimeout(this.watchdog);
          this.watchdog = undefined;
          if (this.pending.length || decoder.decodeQueueSize) this.arm();
          this.painted(frame.timestamp);
        } catch {
          this.stop(1006);
        } finally { frame.close(); }
      },
    });
    this.decoder = decoder;
    decoder.ondequeue = () => {
      if (decoder !== this.decoder || !this.pending.length) return;
      try { this.drain(decoder); }
      catch { this.recover(); }
    };
    decoder.configure({ codec, optimizeForLatency: true,
      hardwareAcceleration: this.software ? 'prefer-software' : 'no-preference' });
    return decoder;
  }

  private reset() {
    const old = this.decoder;
    this.decoder = undefined;
    this.pending = [];
    this.pendingBytes = 0;
    if (old) {
      old.ondequeue = null;
      if (old.state !== 'closed') old.close();
    }
  }

  private drain(decoder: VideoDecoder) {
    this.arm();
    while (this.pending.length && decoder.decodeQueueSize < DECODER_LIMIT) {
      const chunk = this.pending.shift()!;
      this.pendingBytes -= chunk.byteLength;
      decoder.decode(chunk);
    }
  }

  private recover() {
    // A failed or unresponsive first decoder can be replaced in this socket.
    // Once rendered, the old key frame is gone: reconnect for a fresh one.
    if (this.rendered) return this.stop(1006);
    if (this.software) return this.stop(4010);
    this.software = true;
    this.reset();
    try {
      const decoder = this.open();
      this.pending = this.startup.slice();
      // A later key may have superseded unpainted hardware submissions.
      this.unpainted = this.pending.length;
      this.pendingBytes = this.startupBytes;
      this.drain(decoder);
    } catch { this.stop(4010); }
  }

  private arm() {
    // A still Android screen sends no packets. Time only work that has
    // actually arrived and never extend the timeout with more queued input.
    if (this.watchdog === undefined) {
      this.watchdog = setTimeout(() => {
        this.watchdog = undefined;
        this.recover();
      }, 4000);
    }
  }

  push(b: Uint8Array<ArrayBuffer>) {
    const timestamp = Number(new DataView(b.buffer).getBigUint64(1));
    if (!Number.isSafeInteger(timestamp)) throw new Error();
    if (b[0] === 1) { this.config = b.subarray(9); return; }
    if (!this.config) throw new Error();
    const key = b[0] === 2;
    if (key && this.decoder && (this.pending.length || this.decoder.decodeQueueSize >= DECODER_LIMIT)) {
      // Drop an overloaded queue only at a self-contained key frame.
      this.reset();
      this.unpainted = 0;
    }
    this.unpainted++;
    this.latestTimestamp = timestamp;
    const data = key ? new Uint8Array(this.config.length + b.length - 9) : b.subarray(9);
    if (key) { data.set(this.config); data.set(b.subarray(9), this.config.length); }
    const chunk = new EncodedVideoChunk({ type: key ? 'key' : 'delta', timestamp, data });
    if (!this.rendered) {
      if (key) { this.startup = []; this.startupBytes = 0; }
      if (!key && !this.startup.length) throw new Error();
      this.startupBytes += data.length;
      if (this.startup.length >= 60 || this.startupBytes > BYTE_LIMIT) return this.stop(1006);
      this.startup.push(chunk);
    }
    // Dropping a delta would corrupt the reference chain until the next key.
    if (this.pending.length >= PENDING_LIMIT || this.pendingBytes + chunk.byteLength > BYTE_LIMIT) {
      return this.stop(1006);
    }
    this.pending.push(chunk);
    this.pendingBytes += chunk.byteLength;
    try { this.drain(this.decoder ?? this.open()); }
    catch { this.recover(); }
  }

  close() {
    clearTimeout(this.watchdog);
    this.reset();
    this.startup = [];
    this.config = undefined;
  }
}

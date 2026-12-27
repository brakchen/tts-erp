// One decoder per display generation. The gateway sends Annex B configuration
// separately from the key frame, including after orientation changes.
export interface Display {
  type: 'meta';
  width: number;
  height: number;
  rotation: number;
  codec: string;
  displayVersion: number;
}

export class AgentVideo {
  private decoder?: VideoDecoder;
  private config?: Uint8Array;
  private watchdog?: ReturnType<typeof setTimeout>;
  private startup: EncodedVideoChunk[] = [];
  private startupBytes = 0;
  private rendered = false;
  private software = false;

  constructor(
    private readonly display: Display,
    private readonly context: CanvasRenderingContext2D,
    private readonly painted: () => void,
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
          this.rendered = true;
          this.startup = [];
          clearTimeout(this.watchdog);
          this.watchdog = undefined;
          this.painted();
        } catch {
          this.stop(1006);
        } finally { frame.close(); }
      },
    });
    this.decoder = decoder;
    decoder.configure({ codec, optimizeForLatency: true,
      hardwareAcceleration: this.software ? 'prefer-software' : 'no-preference' });
    return decoder;
  }

  private reset() {
    const old = this.decoder;
    this.decoder = undefined;
    if (old && old.state !== 'closed') old.close();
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
      for (const chunk of this.startup) decoder.decode(chunk);
      this.arm();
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
    if (this.decoder && this.decoder.decodeQueueSize > 30) {
      if (!key) return this.stop(1006);
      // Drop an overloaded queue only at a self-contained key frame.
      this.reset();
    }
    const data = key ? new Uint8Array(this.config.length + b.length - 9) : b.subarray(9);
    if (key) { data.set(this.config); data.set(b.subarray(9), this.config.length); }
    const chunk = new EncodedVideoChunk({ type: key ? 'key' : 'delta', timestamp, data });
    if (!this.rendered) {
      if (key) { this.startup = []; this.startupBytes = 0; }
      if (!key && !this.startup.length) throw new Error();
      this.startupBytes += data.length;
      if (this.startup.length >= 60 || this.startupBytes > 8 << 20) return this.stop(1006);
      this.startup.push(chunk);
    }
    this.arm();
    try { (this.decoder ?? this.open()).decode(chunk); }
    catch { this.recover(); }
  }

  close() {
    clearTimeout(this.watchdog);
    this.reset();
    this.startup = [];
    this.config = undefined;
  }
}

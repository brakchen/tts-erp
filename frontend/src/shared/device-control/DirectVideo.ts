const MAX_PACKET = 4 << 20;
const MAX_FRAGMENT = 16 << 10;
const MEDIA = 'm=application 9 UDP/DTLS/SCTP webrtc-datachannel';

function privateAddress(address: string) {
  const octets = address.split('.');
  if (octets.length !== 4 || !octets.every(x => /^(0|[1-9]\d{0,2})$/.test(x) && Number(x) <= 255)) return false;
  const [a, b] = octets.map(Number);
  return a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168);
}

function localCandidate(line: string) {
  const match = /^a=candidate:\d{1,10} [12] udp (\d{1,10}) ([\d.]+) ([1-9]\d{0,4}) typ host(?: (?:ufrag [\w+/]{4,256}|generation \d{1,20})){0,2}$/i.exec(line);
  return !!match && Number(match[1]) <= 0xffffffff && Number(match[3]) <= 65535 && privateAddress(match[2]);
}

// Discard all browser-specific fields, including the foundation, network
// interfaces and mDNS aliases. Signal at most one private UDP endpoint.
function browserHost(pc: RTCPeerConnection) {
  for (const line of pc.localDescription?.sdp.split(/\r?\n/) ?? []) {
    const match = /^a=candidate:\S+ 1 udp \d+ ([\d.]+) (\d{5}) typ host(?: |$)/i.exec(line);
    if (!match || !privateAddress(match[1]) || /\.(0|255)$/.test(match[1])) continue;
    if (Number(match[2]) < 32768 || Number(match[2]) > 65535) continue;
    return `a=candidate:1 1 UDP 2130706431 ${match[1]} ${match[2]} typ host\r\n`;
  }
  return '';
}

// Only the data-only answer emitted by the agent is supported.
// Do not let the browser start ICE checks against other advertised addresses.
const answerLines = [
  /^a=msid-semantic:WMS \*$/,
  /^(v=0|s=-|t=0 0|c=IN IP4 (0\.0\.0\.0|127\.0\.0\.1))$/,
  /^o=- \d+ \d+ IN IP4 (0\.0\.0\.0|127\.0\.0\.1)$/,
  /^a=(ice-lite|extmap-allow-mixed|group:BUNDLE 0|mid:0|setup:active|setup:passive|sendrecv|sctp-port:5000|end-of-candidates)$/,
  /^a=fingerprint:sha-256 ([\dA-F]{2}:){31}[\dA-F]{2}$/i,
  /^a=(ice-ufrag|ice-pwd):[\w+/]{4,256}$/,
  /^a=max-message-size:\d+$/,
  /^a=sctp-init:[\dA-Za-z+/]+=*$/,
];

function agentAnswer(sdp: string, hasHost: boolean) {
  if (typeof sdp !== 'string' || sdp.length > 4096 || /[^\x20-\x7e\r\n]/.test(sdp)) return false;
  const lines = sdp.replace(/\r?\n$/, '').split(/\r?\n/);
  const media = lines.indexOf(MEDIA);
  let endpoint: string | undefined;
  if (media < 1 || lines.lastIndexOf(MEDIA) !== media || (!hasHost && !lines.slice(0, media).includes('a=ice-lite'))) return false;
  for (const [i, line] of lines.entries()) {
    if (i === media) continue;
    if (i > media && localCandidate(line)) {
      // Pion repeats its one bound UDP socket for components 1 and 2.
      const address = line.split(' ').slice(4, 6).join(' ');
      if (endpoint && endpoint !== address) return false;
      endpoint = address;
    }
    else if (!answerLines.some(pattern => pattern.test(line))) return false;
  }
  return !!endpoint && lines.includes('a=sctp-port:5000') && lines[0] === 'v=0' &&
    ['o=', 'c=', 'a=ice-ufrag:', 'a=ice-pwd:', 'a=fingerprint:', 'a=setup:'].every(key =>
      lines.filter(line => line.startsWith(key)).length === 1);
}

export class DirectVideo {
  private peer?: RTCPeerConnection;
  private channel?: RTCDataChannel;
  private timer?: ReturnType<typeof setTimeout>;
  private closed = false;
  private offered = false;
  private answered = false;
  private hasHost = false;
  private finishGathering?: () => void;
  private received = false;
  private buffer = new Uint8Array(0);
  private used = 0;

  constructor(
    private readonly offer: (sdp: string) => void,
    private readonly packet: (b: Uint8Array<ArrayBuffer>) => void,
    private readonly lost: () => void,
  ) {}

  start() {
    if (this.closed || this.peer) return;
    void this.connect().catch(() => this.fail());
  }

  private async connect() {
    const pc = new RTCPeerConnection({ iceServers: [] });
    this.peer = pc;
    this.timer = setTimeout(() => this.fail(), 8000);
    pc.onconnectionstatechange = () => {
      if (['closed', 'failed', 'disconnected'].includes(pc.connectionState)) this.fail();
    };
    pc.ondatachannel = event => { event.channel.close(); this.fail(); };
    const channel = pc.createDataChannel('erp-video-v1', { ordered: true });
    this.channel = channel;
    channel.binaryType = 'arraybuffer';
    channel.onopen = () => clearTimeout(this.timer);
    channel.onclose = channel.onerror = () => this.fail();
    channel.onmessage = event => {
      if (this.closed) return;
      try { this.receive(event.data); } catch { this.fail(); }
    };
    // Build signaling from the original offer, never from localDescription.
    const initial = await pc.createOffer();
    const sdp = initial.sdp;
    if (this.closed) return;
    if (!sdp || sdp.length > 4096 || /[^\x20-\x7e\r\n]|candidates?\s*:/i.test(sdp)) return this.fail();
    await pc.setLocalDescription(initial);
    if (this.closed) return;
    if (!browserHost(pc) && pc.iceGatheringState !== 'complete') {
      await new Promise<void>(resolve => {
        const done = () => {
          clearTimeout(timer);
          pc.onicecandidate = pc.onicegatheringstatechange = null;
          this.finishGathering = undefined;
          resolve();
        };
        const timer = setTimeout(done, 600);
        this.finishGathering = done;
        pc.onicecandidate = pc.onicegatheringstatechange = () => {
          if (browserHost(pc) || pc.iceGatheringState === 'complete') done();
        };
      });
    }
    if (this.closed) return;
    const candidate = browserHost(pc);
    const combined = sdp.trimEnd() + '\r\n' + candidate;
    this.hasHost = !!candidate && combined.length <= 4096;
    this.offered = true;
    this.offer(this.hasHost ? combined : sdp);
  }

  answer(sdp: string) {
    if (this.closed || !this.offered || this.answered || !this.peer) return;
    if (!agentAnswer(sdp, this.hasHost)) return this.fail();
    this.answered = true;
    try {
      void this.peer.setRemoteDescription({ type: 'answer', sdp }).catch(() => this.fail());
    } catch { this.fail(); }
  }

  private receive(data: unknown) {
    if (!this.answered || !(data instanceof ArrayBuffer) || data.byteLength < 2 || data.byteLength > MAX_FRAGMENT) return this.fail();
    const bytes = new Uint8Array(data);
    const total = this.used + bytes.length - 1;
    if (bytes[0] > 1 || total > MAX_PACKET || (!bytes[0] && total === MAX_PACKET)) return this.fail();
    // Bound both retained bytes and object count even for tiny fragments.
    if (total > this.buffer.length) {
      const next = new Uint8Array(Math.min(MAX_PACKET, Math.max(total, this.buffer.length * 2)));
      next.set(this.buffer);
      this.buffer = next;
    }
    this.buffer.set(bytes.subarray(1), this.used);
    this.used = total;
    if (!bytes[0]) return;
    const packet = this.buffer.slice(0, total);
    this.used = 0;
    clearTimeout(this.timer);
    this.received = true;
    this.packet(packet);
  }

  private fail() {
    if (this.closed) return;
    this.close();
    if (this.received) this.lost();
  }

  close() {
    if (this.closed) return;
    this.closed = true;
    clearTimeout(this.timer);
    this.finishGathering?.();
    this.buffer = new Uint8Array(0);
    const { peer, channel } = this;
    this.peer = this.channel = undefined;
    if (channel) {
      channel.onopen = channel.onclose = channel.onerror = channel.onmessage = null;
      channel.close();
    }
    if (peer) {
      peer.onconnectionstatechange = peer.ondatachannel = null;
      peer.close();
    }
  }
}

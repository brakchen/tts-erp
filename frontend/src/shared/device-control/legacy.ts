import { AdbServerClient, type Adb } from '@yume-chan/adb';
import { AdbScrcpyClient, AdbScrcpyOptionsLatest } from '@yume-chan/adb-scrcpy';
import { ScrcpyInstanceId, type ScrcpyControlMessageWriter } from '@yume-chan/scrcpy';
import {
  BitmapVideoFrameRenderer,
  WebCodecsVideoDecoder,
  WebGLVideoFrameRenderer,
} from '@yume-chan/scrcpy-decoder-webcodecs';
import { ReadableStream as TangoReadableStream, WritableStream as TangoWritableStream } from '@yume-chan/stream-extra';
import { WebSocketServerConnector, deviceBridgeUrl, scrcpyServerUrl, type LegacySession } from './websocket-adb';
import type { StreamMetrics } from './streamMetrics';

type ScrcpyClient = AdbScrcpyClient<AdbScrcpyOptionsLatest<boolean>>;
type VideoStream = NonNullable<Awaited<ScrcpyClient['videoStream']>>;

export interface Runtime {
  onInput: () => void;
  connector: WebSocketServerConnector;
  adb: Adb;
  scrcpy: ScrcpyClient;
  video: VideoStream;
  decoder: WebCodecsVideoDecoder;
  controller: ScrcpyControlMessageWriter;
}

const SERVER_PATH = '/data/local/tmp/tts-scrcpy-server-v3.3.3';
async function fetchServer(session: LegacySession, signal: AbortSignal): Promise<Uint8Array> {
  const response = await fetch(scrcpyServerUrl(session.bridgeUrl), {
    signal,
    headers: { Authorization: `Bearer ${session.token}` },
  });
  if (!response.ok) {
    throw new Error(response.status === 503
      ? '主机桥接服务未安装 scrcpy-server，请先运行 bridge.exe -fetch-server。'
      : `读取 scrcpy-server 失败（HTTP ${response.status}）。`);
  }
  return new Uint8Array(await response.arrayBuffer());
}


export async function runLegacy(
  current: LegacySession, host: HTMLElement, signal: AbortSignal, meter: StreamMetrics,
  onReady: (active: Runtime | undefined) => void, preempt: () => void,
) {
  if (!WebCodecsVideoDecoder.isSupported) throw new Error('当前浏览器不支持 WebCodecs，请使用新版 Chrome 或 Edge。');
  const connector = new WebSocketServerConnector(deviceBridgeUrl(current.bridgeUrl), current.token, preempt, meter.onBytes);
  const client = new AdbServerClient(connector);
  let adb: Adb | undefined;
  let scrcpy: ScrcpyClient | undefined;
  let decoder: WebCodecsVideoDecoder | undefined;
  let canvas: HTMLCanvasElement | undefined;
  let ended = false;
  let ready = false;
  let rejectStartup!: (error: Error) => void;
  const interrupted = new Promise<never>((_, reject) => { rejectStartup = reject; });
  const timeout = setTimeout(() => rejectStartup(new Error('未收到设备首帧，请检查主机桥接和手机连接。')), 18000);
  const abort = () => rejectStartup(new Error('会话已关闭'));
  signal.addEventListener('abort', abort, { once: true });

  async function run() {
    const device = await client.createAdb({ serial: current.deviceSerial });
    if (ended) return device.close();
    adb = device;
    const server = await fetchServer(current, signal);
    if (ended) return;
    await AdbScrcpyClient.pushServer(device, new TangoReadableStream<Uint8Array>({
      start(controller) { controller.enqueue(server); controller.close(); },
    }), SERVER_PATH);
    if (ended) return;
    const options = new AdbScrcpyOptionsLatest<boolean>({
      audio: false, control: true, maxSize: 1024, videoBitRate: 4_000_000, maxFps: 30,
      scid: ScrcpyInstanceId.random(), tunnelForward: true,
    });
    const active = await AdbScrcpyClient.start(device, SERVER_PATH, options);
    if (ended) return active.close();
    scrcpy = active;
    void active.output.pipeTo(new TangoWritableStream<string>({ write() {} })).catch(() => undefined);
    const video = await active.videoStream;
    if (ended) return;
    if (!video) throw new Error('设备没有返回视频流。');
    const controller = active.controller;
    if (!controller) throw new Error('scrcpy 控制通道未建立。');
    canvas = document.createElement('canvas');
    canvas.style.cssText = 'width:100%;height:100%;object-fit:contain;display:block;pointer-events:none';
    host.replaceChildren(canvas);
    const renderer = WebGLVideoFrameRenderer.isSupported
      ? new WebGLVideoFrameRenderer(canvas)
      : new BitmapVideoFrameRenderer(canvas);
    const player: WebCodecsVideoDecoder = new WebCodecsVideoDecoder({
      codec: video.metadata.codec,
      renderer: {
        setSize(width, height) {
          if (ended) return;
          meter.onDisplay(width, height);
          renderer.setSize(width, height);
        },
        async draw(frame) {
          if (ended) return;
          await renderer.draw(frame);
          if (ended) return;
          meter.onFrame();
          if (!ready) {
            clearTimeout(timeout);
            ready = true;
            onReady({ onInput: meter.onInput, connector, adb: device, scrcpy: active, video, decoder: player, controller });
          }
        },
      },
    });
    decoder = player;
    await video.stream.pipeTo(player.writable);
  }

  try {
    await Promise.race([run(), interrupted]);
  } finally {
    ended = true;
    clearTimeout(timeout);
    signal.removeEventListener('abort', abort);
    if (ready) onReady(undefined);
    canvas?.remove();
    connector.close();
    decoder?.dispose();
    void scrcpy?.close().catch(() => undefined);
    void adb?.close().catch(() => undefined);
  }
}

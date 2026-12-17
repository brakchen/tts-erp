import { keyboardInput, textChunks, type AgentKey } from './keyboard';
import { AgentStream, terminal } from './AgentStream';
import { useLoadingToast } from '../read-toast';
import { Alert, Button } from '@heroui/react';
import { AdbServerClient, type Adb } from '@yume-chan/adb';
import { AdbScrcpyClient, AdbScrcpyOptionsLatest } from '@yume-chan/adb-scrcpy';
import {
  AndroidKeyCode,
  AndroidKeyEventAction,
  AndroidMotionEventAction,
  AndroidMotionEventButton,
  ScrcpyInstanceId,
  ScrcpyPointerId,
  type ScrcpyControlMessageWriter,
} from '@yume-chan/scrcpy';
import {
  BitmapVideoFrameRenderer,
  WebCodecsVideoDecoder,
  WebGLVideoFrameRenderer,
} from '@yume-chan/scrcpy-decoder-webcodecs';
import { ReadableStream as TangoReadableStream, WritableStream as TangoWritableStream } from '@yume-chan/stream-extra';
import { useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent } from 'react';
import { ApiError, requestJson } from '../api/client';
import { errorCopy } from '../api/error-copy';
import { RECONNECT_MAX_ATTEMPTS, reconnectDelay, sessionReconnectable } from './reconnect';
import {
  WebSocketServerConnector,
  decodeDeviceControlSession,
  deviceBridgeUrl,
  scrcpyServerUrl,
  type DeviceControlSession, type LegacySession, type AgentSession,
} from './websocket-adb';

export type DeviceControlTarget =
  | { incidentId: string }
  | { resourceId: string }
  | { deviceSerial: string };

interface Props {
  rootPath: string;
  open: boolean;
  target?: DeviceControlTarget;
  title?: string;
  /** Pre-issued session for tests or hosts that already obtained a token. */
  sessionOverride?: DeviceControlSession;
  onClose: () => void;
}

type Phase = 'idle' | 'authorizing' | 'connecting' | 'reconnecting' | 'occupied' | 'streaming' | 'error';
interface Occupied { code: 'DEVICE_CONTROL_OCCUPIED' | 'DEVICE_BUSY' }
type ScrcpyClient = AdbScrcpyClient<AdbScrcpyOptionsLatest<boolean>>;
type VideoStream = NonNullable<Awaited<ScrcpyClient['videoStream']>>;

interface Runtime {
  connector: WebSocketServerConnector;
  adb: Adb;
  scrcpy: ScrcpyClient;
  video: VideoStream;
  decoder: WebCodecsVideoDecoder;
  controller: ScrcpyControlMessageWriter;
}

const SERVER_PATH = '/data/local/tmp/tts-scrcpy-server-v3.3.3';
const PHASE_LABEL: Record<Phase, string> = {
  idle: '准备中…',
  authorizing: '正在申请操控权限…',
  connecting: '正在连接设备…',
  reconnecting: '连接中断，正在重连…',
  occupied: '设备已被占用',
  streaming: '已连接',
  error: '连接失败',
};

function targetKey(target?: DeviceControlTarget): string {
  if (!target) return '';
  if ('incidentId' in target) return `i:${target.incidentId}`;
  if ('resourceId' in target) return `r:${target.resourceId}`;
  return `d:${target.deviceSerial}`;
}

function apiErrorCode(error: unknown): string | undefined {
  if (!(error instanceof ApiError)) return undefined;
  const detail = error.detail;
  return typeof detail === 'object' && detail !== null && !Array.isArray(detail)
    ? (detail as Record<string, unknown>).code as string | undefined
    : undefined;
}

function controlError(error: unknown): string {
  if (error instanceof ApiError) {
    const code = apiErrorCode(error);
    switch (code) {
      case 'DEVICE_BRIDGE_NOT_CONFIGURED':
        return '未配置设备桥接服务。请设置 TTS_ERP_DEVICE_BRIDGE_URL 与 TTS_ERP_DEVICE_BRIDGE_SECRET。';
      case 'DEVICE_BUSY':
        return '设备正在执行自动任务，请等任务结束后再操控。';
      case 'DEVICE_NOT_BOUND':
        return '设备未绑定到店铺，请先在设备绑定管理中登记。';
      case 'DEVICE_DISABLED':
        return '设备已停用，请先在设备绑定管理中启用。';
      case 'DEVICE_CONTROL_NOT_AVAILABLE':
        return '该人工待办已处理，或当前设备不允许远程操控。';
      case 'DEVICE_SERIAL_INVALID':
        return '设备序列号无效。';
      case 'DEVICE_NOT_FOUND':
        return '设备不存在或当前不可用。';
      default:
        return errorCopy(error);
    }
  }
  if (error instanceof Error) return error.message;
  return '远程操控连接失败';
}

function clamp(value: number, minimum: number, maximum: number): number {
  return Math.min(maximum, Math.max(minimum, value));
}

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

async function dispose(runtime: Runtime | undefined): Promise<void> {
  if (!runtime) return;
  try {
    await runtime.scrcpy.close();
  } catch {
    // Best-effort cleanup.
  }
  try {
    runtime.decoder.dispose();
  } catch {
    // Best-effort cleanup.
  }
  try {
    await runtime.adb.close();
  } catch {
    // Best-effort cleanup.
  }
  runtime.connector.close();
}

export default function DeviceControlDialog({ rootPath, open, target, title, sessionOverride, onClose }: Props) {
  const [phase, setPhase] = useState<Phase>('idle');
  const [error, setError] = useState<string>();
  const [session, setSession] = useState<DeviceControlSession>();
  const [occupied, setOccupied] = useState<Occupied>();
  const [attempt, setAttempt] = useState<{ force: boolean; nonce: number; key: string }>({ force: false, nonce: 0, key: '' });
  const [text, setText] = useState('');
  const agent = useRef<AgentStream | undefined>(undefined);
  const runtime = useRef<Runtime | undefined>(undefined);
  const viewport = useRef<HTMLDivElement | null>(null);
  const canvasHost = useRef<HTMLDivElement | null>(null);
  const keyboardInputRef = useRef<HTMLInputElement | null>(null);
  const inputQueue = useRef<Promise<void>>(Promise.resolve());
  const preempted = useRef(false);
  const key = targetKey(target);

  useEffect(() => {
    if (open) return;
    setAttempt({ force: false, nonce: 0, key: '' });
    setOccupied(undefined);
  }, [open]);

  useEffect(() => {
    if (!open || !target) return;
    const abort = new AbortController();
    let here = true;
    let acquired: DeviceControlSession | undefined;
    let heartbeatTimer: ReturnType<typeof setInterval> | undefined;
    let failures = 0;
    const force = attempt.key === key ? attempt.force : false;
    preempted.current = false;
    inputQueue.current = Promise.resolve();
    setPhase('authorizing');
    setError(undefined);
    setSession(undefined);
    setOccupied(undefined);

    function preempt() {
      if (preempted.current) return;
      preempted.current = true;
      setPhase('error');
      setError('设备已被其他会话接管');
      agent.current?.close();
      agent.current = undefined;
      const active = runtime.current;
      runtime.current = undefined;
      void dispose(active);
    }

    async function acquire(): Promise<DeviceControlSession | undefined> {
      if (sessionOverride) return sessionOverride;
      try {
        const response = await requestJson<unknown>(
          rootPath,
          '/v2/daily-video/device-control/session',
          { method: 'POST', body: JSON.stringify({ ...target, force }), signal: abort.signal },
        );
        return decodeDeviceControlSession(response.data);
      } catch (reason) {
        if (reason instanceof ApiError) {
          const code = apiErrorCode(reason);
          if (code === 'DEVICE_CONTROL_OCCUPIED' || code === 'DEVICE_BUSY') {
            if (here) {
              setPhase('occupied');
              setOccupied({ code });
            }
            return undefined;
          }
        }
        throw reason;
      }
    }

    function startHeartbeat(current: DeviceControlSession) {
      heartbeatTimer = setInterval(() => {
        if (!here || preempted.current) return;
        void requestJson(rootPath, `/v2/daily-video/device-control/session/${encodeURIComponent(current.sessionId)}/heartbeat`, {
          method: 'POST',
          body: JSON.stringify({
            deviceSerial: current.deviceSerial,
            generation: current.generation,
            requestId: crypto.randomUUID(),
          }),
        }).catch((reason: unknown) => {
          if (!here || preempted.current) return;
          if (reason instanceof ApiError && [401, 403, 409].includes(reason.status)) preempt();
        });
      }, 20_000);
    }

    async function runPipeline(current: LegacySession): Promise<void> {
      const connector = new WebSocketServerConnector(
        deviceBridgeUrl(current.bridgeUrl),
        current.token,
        preempt,
      );
      const client = new AdbServerClient(connector);
      let adb: Adb | undefined;
      let scrcpy: ScrcpyClient | undefined;
      let decoder: WebCodecsVideoDecoder | undefined;
      let built: Runtime | undefined;
      let released = false;
      let stableTimer: ReturnType<typeof setTimeout> | undefined;
      const cleanupLocal = async () => {
        if (released) return;
        released = true;
        if (scrcpy) {
          try { await scrcpy.close(); } catch { /* best effort */ }
        }
        if (decoder) {
          try { decoder.dispose(); } catch { /* best effort */ }
        }
        if (adb) {
          try { await adb.close(); } catch { /* best effort */ }
        }
        connector.close();
      };
      try {
        adb = await client.createAdb({ serial: current.deviceSerial });
        if (!here) return;
        const server = await fetchServer(current, abort.signal);
        await AdbScrcpyClient.pushServer(
          adb,
          new TangoReadableStream<Uint8Array>({
            start(controller) {
              controller.enqueue(server);
              controller.close();
            },
          }),
          SERVER_PATH,
        );
        if (!here) return;
        const options = new AdbScrcpyOptionsLatest<boolean>({
          audio: false,
          control: true,
          maxSize: 1024,
          videoBitRate: 4_000_000,
          maxFps: 30,
          scid: ScrcpyInstanceId.random(),
          tunnelForward: true,
        });
        scrcpy = await AdbScrcpyClient.start(adb, SERVER_PATH, options);
        void scrcpy.output.pipeTo(new TangoWritableStream<string>({
          write() {
            // Drain scrcpy server logs; they are diagnostic only.
          },
        })).catch(() => undefined);
        if (!here) return;
        const video = await scrcpy.videoStream;
        if (!here) return;
        if (!video) throw new Error('设备没有返回视频流。');
        const controller = scrcpy.controller;
        if (!controller) throw new Error('scrcpy 控制通道未建立。');
        if (!WebCodecsVideoDecoder.isSupported) throw new Error('当前浏览器不支持 WebCodecs，请使用 Chrome 或 Edge。');

        const canvas = document.createElement('canvas');
        canvas.style.width = '100%';
        canvas.style.height = '100%';
        canvas.style.objectFit = 'contain';
        canvas.style.display = 'block';
        canvas.style.touchAction = 'none';
        const renderer = WebGLVideoFrameRenderer.isSupported
          ? new WebGLVideoFrameRenderer(canvas)
          : new BitmapVideoFrameRenderer(canvas);
        decoder = new WebCodecsVideoDecoder({ codec: video.metadata.codec, renderer });
        built = { connector, adb, scrcpy, video, decoder, controller };
        runtime.current = built;
        released = true;
        canvasHost.current?.replaceChildren(canvas);
        setPhase('streaming');
        // Reset the retry budget only after the stream has stayed up briefly;
        // a flapping connection still exhausts the attempts.
        stableTimer = setTimeout(() => { failures = 0; }, 5_000);
        // Resolves or rejects when the stream ends; the retry loop decides what
        // happens next. Preemption and dialog close set their own flags.
        await video.stream.pipeTo(decoder.writable).catch(() => undefined);
      } finally {
        if (stableTimer) clearTimeout(stableTimer);
        if (built) {
          if (runtime.current === built) runtime.current = undefined;
          await dispose(built);
        } else {
          await cleanupLocal();
        }
      }
    }

    async function refresh(current: DeviceControlSession): Promise<DeviceControlSession> {
      const response = await requestJson<unknown>(
        rootPath,
        `/v2/daily-video/device-control/session/${encodeURIComponent(current.sessionId)}/token`,
        {
          method: 'POST',
          body: JSON.stringify({
            deviceSerial: current.deviceSerial,
            generation: current.generation,
            requestId: crypto.randomUUID(),
          }),
          signal: abort.signal,
        },
      );
      const refreshed = decodeDeviceControlSession(response.data);
      if (refreshed.sessionId !== current.sessionId || refreshed.generation !== current.generation ||
          refreshed.deviceSerial !== current.deviceSerial || refreshed.transport !== current.transport) throw new Error('会话信息已变更');
      return { ...refreshed, mode: current.mode, automationBusy: refreshed.automationBusy ?? current.automationBusy };
    }

    async function runAgent(first: AgentSession) {
      let current = first;
      while (here && !preempted.current) {
        try {
          if (failures) {
            setPhase('reconnecting');
            await new Promise(resolve => setTimeout(resolve, reconnectDelay(failures - 1)));
            if (!here || preempted.current) return;
            const next = await refresh(current);
            if (!here || preempted.current || next.transport !== 'agent-stream-v1') return;
            current = next;
            setSession(current);
          }
          if (!canvasHost.current) return;
          const stream = agent.current = new AgentStream();
          setPhase(failures ? 'reconnecting' : 'connecting');
          let stable: ReturnType<typeof setTimeout> | undefined;
          const code = await stream.run(current, canvasHost.current, () => {
            if (!here || preempted.current) return;
            setPhase('streaming');
            if (!stable) stable = setTimeout(() => { failures = 0; }, 5000);
          });
          if (stable) clearTimeout(stable);
          if (!here || preempted.current) return;
          if (terminal[code]) {
            setError(terminal[code]);
            break;
          }
        } catch (reason) {
          if (!here || preempted.current) return;
          if (reason instanceof ApiError && [401, 403, 404, 409].includes(reason.status)) {
            setError(controlError(reason));
            break;
          }
        }
        if (++failures > RECONNECT_MAX_ATTEMPTS) {
          setError('连接中断，自动重连失败，请关闭后重试。');
          break;
        }
      }
      if (here && !preempted.current) {
        clearInterval(heartbeatTimer);
        setPhase('error');
      }
    }

    async function connectWithRetry() {
      let current: DeviceControlSession;
      try {
        const acquiredSession = await acquire();
        if (!acquiredSession) return;
        current = acquiredSession;
      } catch (reason) {
        if (here && !abort.signal.aborted) {
          setPhase('error');
          setError(controlError(reason));
        }
        return;
      }
      if (!here) return;

      acquired = current;
      setSession(current);
      startHeartbeat(current);

      if (current.transport === 'agent-stream-v1') return runAgent(current);
      let streamed = false;
      let lastError: unknown;
      while (here && !preempted.current) {
        setPhase(streamed || failures > 0 ? 'reconnecting' : 'connecting');
        try {
          if (current.transport === 'agent-stream-v1') return;
          await runPipeline(current);
          streamed = true;
        } catch (reason) {
          if (!here || preempted.current) return;
          lastError = reason;
          if (reason instanceof Error && reason.message.includes('WebCodecs')) {
            setPhase('error');
            setError(controlError(reason));
            return;
          }
        }
        if (!here || preempted.current) return;
        let refreshError: unknown;
        if (!sessionReconnectable(current.expiresAt)) {
          try {
            current = await refresh(current);
            setSession(current);
          } catch (reason) {
            if (!here || preempted.current) return;
            if (reason instanceof ApiError && reason.status === 409) {
              preempt();
              return;
            }
            refreshError = reason;
          }
        }
        if (!sessionReconnectable(current.expiresAt)) {
          if (failures >= RECONNECT_MAX_ATTEMPTS) {
            setPhase('error');
            setError(refreshError ? controlError(refreshError) : '无法续签会话，请关闭后重新打开远程操控。');
            return;
          }
          const retryDelay = reconnectDelay(failures);
          failures += 1;
          setPhase('reconnecting');
          await new Promise<void>((resolve) => { setTimeout(resolve, retryDelay); });
          continue;
        }
        if (failures >= RECONNECT_MAX_ATTEMPTS) {
          setPhase('error');
          setError(lastError ? controlError(lastError) : '连接中断，自动重连失败，请关闭后重试。');
          return;
        }
        const delay = reconnectDelay(failures);
        failures += 1;
        setPhase('reconnecting');
        await new Promise<void>((resolve) => { setTimeout(resolve, delay); });
      }
    }

    void connectWithRetry();

    function shutdown() {
      if (!here) return;
      here = false;
      abort.abort();
      if (heartbeatTimer) clearInterval(heartbeatTimer);
      if (acquired) {
        void requestJson(rootPath, `/v2/daily-video/device-control/session/${encodeURIComponent(acquired.sessionId)}/release`, {
          method: 'POST', keepalive: true,
          body: JSON.stringify({
            deviceSerial: acquired.deviceSerial,
            generation: acquired.generation,
            requestId: crypto.randomUUID(),
          }),
        }).catch(() => undefined);
      }
      agent.current?.close();
      agent.current = undefined;
      const active = runtime.current;
      runtime.current = undefined;
      void dispose(active);
    }
    window.addEventListener('pagehide', shutdown);
    return () => {
      window.removeEventListener('pagehide', shutdown);
      shutdown();
    };
  }, [attempt, key, open, rootPath, sessionOverride]);

  useEffect(() => {
    if (!open) return undefined;
    const node = viewport.current;
    if (!node) return undefined;
    const wheel = (event: WheelEvent) => {
      const active = runtime.current;
      if (!active) return;
      const point = mapPoint(active, node, event.clientX, event.clientY);
      if (!point) return;
      event.preventDefault();
      void active.controller.injectScroll({
        videoWidth: point.width,
        videoHeight: point.height,
        pointerX: point.x,
        pointerY: point.y,
        scrollX: -event.deltaX / 100,
        scrollY: -event.deltaY / 100,
        buttons: 0,
      }).catch(() => undefined);
    };
    node.addEventListener('wheel', wheel, { passive: false });
    return () => node.removeEventListener('wheel', wheel);
  }, [open]);

  const connecting = phase === 'idle' || phase === 'authorizing' || phase === 'connecting' || phase === 'reconnecting';
  useLoadingToast(open && connecting, PHASE_LABEL[phase]);
  if (!open) return null;

  function pointOf(event: ReactPointerEvent<HTMLDivElement>) {
    const current = runtime.current;
    return current ? mapPoint(current, event.currentTarget, event.clientX, event.clientY) : undefined;
  }

  function touch(action: AndroidMotionEventAction, event: ReactPointerEvent<HTMLDivElement>) {
    const current = runtime.current;
    if (agent.current) {
      const phase = action === AndroidMotionEventAction.Down ? 'down' : action === AndroidMotionEventAction.Move ? 'move' : action === AndroidMotionEventAction.Up ? 'up' : undefined;
      if (phase) agent.current.touch(phase, event.pointerId, event.clientX, event.clientY);
      return;
    }
    const point = pointOf(event);
    if (!current || !point) return;
    event.preventDefault();
    const pointerId = event.pointerType === 'mouse' ? ScrcpyPointerId.Finger : BigInt(event.pointerId);
    void current.controller.injectTouch({
      action,
      pointerId,
      videoWidth: point.width,
      videoHeight: point.height,
      pointerX: point.x,
      pointerY: point.y,
      pressure: event.pressure || 1,
      actionButton: AndroidMotionEventButton.Primary,
      buttons: event.buttons,
    }).catch(() => undefined);
  }

  function queueInput(operation: () => void | Promise<void>) {
    inputQueue.current = inputQueue.current.then(operation).catch(() => undefined);
  }

  function press(keyCode: AndroidKeyCode, agentKey?: AgentKey) {
    if (agent.current) { agent.current.key(agentKey ?? (keyCode === AndroidKeyCode.AndroidHome ? 'home' : 'recent')); return; }
    const current = runtime.current;
    if (!current) return;
    queueInput(async () => {
      if (runtime.current !== current) return;
      await current.controller.injectKeyCode({
        action: AndroidKeyEventAction.Down,
        keyCode,
        metaState: 0,
        repeat: 0,
      });
      if (runtime.current === current) await current.controller.injectKeyCode({
        action: AndroidKeyEventAction.Up,
        keyCode,
        metaState: 0,
        repeat: 0,
      });
    });
  }

  function back() {
    if (agent.current) { agent.current.key('back'); return; }
    const current = runtime.current;
    if (!current) return;
    queueInput(async () => {
      if (runtime.current !== current) return;
      await current.controller.backOrScreenOn(AndroidKeyEventAction.Down);
      if (runtime.current === current) await current.controller.backOrScreenOn(AndroidKeyEventAction.Up);
    });
  }

  function insertText(value: string): boolean {
    if (!value || phase !== 'streaming') return false;
    if (agent.current) {
      agent.current.text(value);
      return true;
    }
    const current = runtime.current;
    if (!current) return false;
    for (const chunk of textChunks(value)) {
      queueInput(() => runtime.current === current ? current.controller.injectText(chunk) : undefined);
    }
    return true;
  }

  function sendText() {
    const value = text;
    if (insertText(value)) setText('');
  }

  function onKeyboard(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (phase !== 'streaming') return;
    const input = keyboardInput(event.nativeEvent);
    if (!input) return;
    event.preventDefault();
    if (input.type === 'text') insertText(input.text);
    else press(input.code, input.key);
  }

  function forceTakeover() {
    setOccupied(undefined);
    setError(undefined);
    setPhase('authorizing');
    setAttempt({ force: true, nonce: Date.now(), key });
  }

  return <div className="fixed inset-0 z-50 flex min-h-0 flex-col gap-2 bg-black/95 p-3 text-white" role="dialog" aria-modal="true" aria-label={title ?? '远程操控设备'}>
    <div className="flex flex-wrap items-center gap-2">
      <h2 className="text-lg font-semibold">{title ?? '远程操控设备'}</h2>
      {session && <span className="text-sm text-white/70">{session.transport === 'agent-stream-v1' && '操作者为当前账号 · '}{session.deviceSerial} · {session.mode === 'hold' ? '人工处理' : '空闲设备'}</span>}
      <span className="text-sm text-white/60">{!connecting && PHASE_LABEL[phase]}</span>
      <div className="ml-auto flex flex-wrap gap-2">
        <Button size="sm" variant="secondary" isDisabled={phase !== 'streaming'} onPress={back}>返回</Button>
        <Button size="sm" variant="secondary" isDisabled={phase !== 'streaming'} onPress={() => press(AndroidKeyCode.AndroidHome)}>主页</Button>
        <Button size="sm" variant="secondary" isDisabled={phase !== 'streaming'} onPress={() => press(AndroidKeyCode.Enter)}>{session?.transport === 'agent-stream-v1' ? '最近任务' : '回车'}</Button>
        <Button size="sm" variant="danger" onPress={onClose}>关闭</Button>
      </div>
    </div>
    {session?.automationBusy && <p className="rounded-md border border-amber-400/50 bg-amber-400/10 px-3 py-2 text-sm text-amber-100">设备上的自动任务可能仍在执行，人工操作可能与其冲突。</p>}
    {error && <Alert status="danger"><Alert.Content><Alert.Title>无法操控设备</Alert.Title><Alert.Description>{error}</Alert.Description></Alert.Content></Alert>}
    {phase === 'occupied' && occupied && <div role="alert" className="rounded-lg border border-amber-400/60 bg-amber-400/10 p-4 text-sm">
      <p className="font-semibold">{occupied.code === 'DEVICE_CONTROL_OCCUPIED' ? '设备正在被另一个会话操控' : '设备正在执行自动任务'}</p>
      <p className="mt-2 text-white/75">{occupied.code === 'DEVICE_CONTROL_OCCUPIED'
        ? '强行抢占会关闭对方当前的连接。'
        : '强行抢占可能与当前自动任务冲突，导致任务失败或结果未知。'}</p>
      <div className="mt-3 flex flex-wrap gap-2">
        <Button size="sm" variant="secondary" onPress={onClose}>取消</Button>
        <Button size="sm" variant="danger" onPress={forceTakeover}>强行抢占</Button>
      </div>
    </div>}
    <div
      ref={viewport}
      className="relative min-h-0 flex-1 touch-none overflow-hidden rounded-lg bg-black focus-within:outline-2 focus-within:outline-offset-[-2px] focus-within:outline-white/70"
      onContextMenu={(event) => event.preventDefault()}
      onKeyDown={onKeyboard}
      onCompositionEnd={(event) => {
        insertText(event.data);
        if (keyboardInputRef.current) keyboardInputRef.current.value = '';
      }}
      onPaste={(event) => {
        event.preventDefault();
        const value = event.clipboardData.getData('text');
        if (value) insertText(value);
      }}
      onPointerDown={(event) => {
        event.preventDefault();
        keyboardInputRef.current?.focus();
        event.currentTarget.setPointerCapture(event.pointerId);
        touch(AndroidMotionEventAction.Down, event);
      }}
      onPointerMove={(event) => touch(event.buttons === 0 ? AndroidMotionEventAction.HoverMove : AndroidMotionEventAction.Move, event)}
      onPointerUp={(event) => touch(AndroidMotionEventAction.Up, event)}
      onPointerCancel={(event) => agent.current ? agent.current.cancel() : touch(AndroidMotionEventAction.Up, event)}
      onLostPointerCapture={() => agent.current?.cancel()}
      onPointerLeave={(event) => {
        if (event.pointerType === 'mouse') touch(AndroidMotionEventAction.HoverExit, event);
      }}
    >
      <div ref={canvasHost} className="absolute inset-0" />
      <input
        ref={keyboardInputRef}
        className="pointer-events-none absolute inset-0 h-full w-full opacity-0"
        aria-label="手机键盘输入"
        autoComplete="off"
        spellCheck={false}
        readOnly={phase !== 'streaming'}
      />
    </div>
    <div className="flex flex-wrap items-center gap-2">
      <input
        className="h-10 min-w-64 flex-1 rounded-md border border-white/20 bg-white/10 px-3 text-white placeholder:text-white/40"
        value={text}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && !event.nativeEvent.isComposing && event.nativeEvent.keyCode !== 229) {
            event.preventDefault();
            sendText();
          }
        }}
        placeholder="输入文字后发送到手机当前输入框"
        aria-label="发送文字到手机"
        maxLength={500}
      />
      <Button size="sm" variant="secondary" isDisabled={phase !== 'streaming' || !text} onPress={sendText}>发送文字</Button>
      <span className="text-xs text-white/50">画面聚焦后可用键盘直接输入；返回/主页/回车在工具栏。</span>
    </div>
  </div>;
}

function mapPoint(runtime: Runtime, node: HTMLDivElement, clientX: number, clientY: number) {
  const width = runtime.video.width;
  const height = runtime.video.height;
  if (!width || !height) return undefined;
  const rect = node.getBoundingClientRect();
  if (!rect.width || !rect.height) return undefined;
  const scale = Math.min(rect.width / width, rect.height / height);
  const displayWidth = width * scale;
  const displayHeight = height * scale;
  const left = rect.left + (rect.width - displayWidth) / 2;
  const top = rect.top + (rect.height - displayHeight) / 2;
  return {
    x: clamp((clientX - left) / displayWidth, 0, 1) * width,
    y: clamp((clientY - top) / displayHeight, 0, 1) * height,
    width,
    height,
  };
}

import { useEffect, useRef, useState } from 'react';
import { AgentStream, terminal } from './AgentStream';
import { runLegacy, type Runtime } from './legacy';
import { StreamMetrics } from './streamMetrics';
import { ApiError, requestJson } from '../api/client';
import { errorCopy } from '../api/error-copy';
import { RECONNECT_MAX_ATTEMPTS, reconnectDelay, sessionReconnectable } from './reconnect';
import { decodeDeviceControlSession, type DeviceControlSession } from './websocket-adb';

export type DeviceControlTarget =
  | { incidentId: string }
  | { resourceId: string }
  | { deviceSerial: string };


type Phase = 'idle' | 'authorizing' | 'connecting' | 'reconnecting' | 'syncing' | 'occupied' | 'streaming' | 'error';
interface Occupied { code: 'DEVICE_CONTROL_OCCUPIED' | 'DEVICE_BUSY' }

export const PHASE_LABEL: Record<Phase, string> = {
  idle: '准备中…',
  authorizing: '正在申请操控权限…',
  connecting: '正在连接设备…',
  reconnecting: '连接中断，正在重连…',
  syncing: '画面延迟，正在同步…',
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
    : error.code;
}

function controlError(error: unknown): string {
  if (error instanceof ApiError) {
    const code = apiErrorCode(error) ?? error.code;
    switch (code) {
      case 'DEVICE_BRIDGE_NOT_CONFIGURED':
        return '未配置设备桥接服务。请设置 TTS_ERP_DEVICE_BRIDGE_URL 与 TTS_ERP_DEVICE_BRIDGE_SECRET。';
      case 'DEVICE_CONTROL_PREEMPTED':
        return '原操控会话已结束，请重新连接。';
      case 'DEVICE_CONTROL_EXPIRED':
        return '操控会话已超时，请重新连接。';
      case 'DEVICE_UNAUTHORIZED':
        return '手机未授权 USB 调试，请解锁手机并确认授权。';
      case 'DEVICE_OFFLINE':
        return '手机已离线，请检查 USB 或无线调试连接。';
      case 'HOST_OFFLINE':
        return '设备助手离线，请检查主机电源和网络。';
      case 'AGENT_UPDATING':
        return '设备助手正在更新，请稍后重试。';
      case 'ROUTE_PENDING':
        return '设备归属尚未同步，请在设备绑定页检查主机状态。';
      case 'CHANNEL_OFFLINE':
        return '设备助手与网关的连接已中断，请检查主机网络。';
      case 'AGENT_GATEWAY_NOT_CONFIGURED':
        return '设备网关尚未配置，请联系管理员。';
      case 'DEVICE_BUSY':
        return '设备正在执行自动任务，请等任务结束后再操控。';
      case 'DEVICE_NOT_BOUND':
        return '未找到可用的远控连接，请确认设备助手已接入手机，再刷新设备列表。';
      case 'DEVICE_DISABLED':
        return '当前设备无法远控，请在设备助手中检查手机状态和远控开关。';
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
  if (error instanceof Error && error.name === 'TimeoutError') return '等待 ERP 响应超时，请检查网络后重试。';
  if (error instanceof Error) return error.message;
  return '远程操控连接失败';
}


function deadline(ms: number, parent?: AbortSignal) {
  const controller = new AbortController();
  const cancel = () => controller.abort();
  parent?.addEventListener('abort', cancel, { once: true });
  if (parent?.aborted) cancel();
  const timer = setTimeout(() => controller.abort(new DOMException('超时', 'TimeoutError')), ms);
  return {
    signal: controller.signal,
    clear() { clearTimeout(timer); parent?.removeEventListener('abort', cancel); },
  };
}

function leaseBody(current: DeviceControlSession) {
  return JSON.stringify({ deviceSerial: current.deviceSerial, generation: current.generation, requestId: crypto.randomUUID() });
}

function endpoint(current: DeviceControlSession, action: 'release' | 'heartbeat' | 'token') {
  return '/v2/daily-video/device-control/session/' + encodeURIComponent(current.sessionId) + '/' + action;
}

export function useControlSession(rootPath: string, open: boolean, target?: DeviceControlTarget, sessionOverride?: DeviceControlSession) {
  const [phase, setPhase] = useState<Phase>('idle');
  const [error, setError] = useState<string>();
  const [session, setSession] = useState<DeviceControlSession>();
  const [occupied, setOccupied] = useState<Occupied>();
  const [attempt, setAttempt] = useState<{ force: boolean; nonce: number; key: string }>({ force: false, nonce: 0, key: '' });
  const agent = useRef<AgentStream | undefined>(undefined);
  const runtime = useRef<Runtime | undefined>(undefined);
  const canvasHost = useRef<HTMLDivElement | null>(null);
  const [meter, setMeter] = useState(() => new StreamMetrics());
  const key = targetKey(target);
  const pendingRelease = useRef<Promise<unknown> | undefined>(undefined);

  function retry(force = false) {
    setAttempt(previous => ({ key, nonce: previous.nonce + 1, force }));
  }

  useEffect(() => {
    if (open) return;
    setAttempt({ key: '', nonce: 0, force: false });
    setSession(undefined);
    setPhase('idle');
    setOccupied(undefined);
    setError(undefined);
  }, [open]);

  useEffect(() => {
    if (!open || !target) return;
    const abort = new AbortController();
    const stats = new StreamMetrics();
    setMeter(stats);
    let acquired: DeviceControlSession | undefined;
    let heartbeatTimer: ReturnType<typeof setTimeout> | undefined;
    let stable: ReturnType<typeof setTimeout> | undefined;
    let delay: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;
    let allowDirect = true;
    let autoRetryUntil = 0;
    const force = attempt.key === key && attempt.force;
    setPhase('authorizing');
    setError(undefined);
    setSession(undefined);
    setOccupied(undefined);

    function release(current: DeviceControlSession) {
      const limit = deadline(4000);
      pendingRelease.current = requestJson(rootPath, endpoint(current, 'release'), {
        method: 'POST', keepalive: true, body: leaseBody(current), signal: limit.signal,
      }).catch(() => undefined).finally(limit.clear);
    }

    function shutdown() {
      if (abort.signal.aborted) return;
      abort.abort();
      clearTimeout(heartbeatTimer);
      clearTimeout(stable);
      clearTimeout(delay);
      agent.current?.close();
      agent.current = undefined;
      runtime.current = undefined;
      if (acquired) release(acquired);
    }

    function fail(message: string) {
      if (abort.signal.aborted) return;
      shutdown();
      setPhase('error');
      setError(message);
    }

    async function request(path: string, body: string, initial = false) {
      // Let a late session grant finish after close so it can be released.
      const limit = deadline(initial ? 12000 : 6000, initial ? undefined : abort.signal);
      const started = performance.now();
      try {
        const response = await requestJson<unknown>(rootPath, path, { method: 'POST', body, signal: limit.signal });
        stats.ack(performance.now() - started);
        return response.data;
      } finally { limit.clear(); }
    }

    function heartbeat(current: DeviceControlSession, wait = 20000) {
      heartbeatTimer = setTimeout(async () => {
        if (abort.signal.aborted) return;
        try {
          await request(endpoint(current, 'heartbeat'), leaseBody(current));
        } catch (reason) {
          if (abort.signal.aborted) return;
          if (reason instanceof ApiError && [401, 403, 404, 409].includes(reason.status)) {
            fail(controlError(reason));
            return;
          }
          stats.heartbeatFailed = true;
        }
        if (!abort.signal.aborted) heartbeat(current, stats.heartbeatFailed ? 5000 : 20000);
      }, wait);
    }

    async function refresh(current: DeviceControlSession): Promise<DeviceControlSession> {
      const next = decodeDeviceControlSession(await request(endpoint(current, 'token'), leaseBody(current)));
      if (next.sessionId !== current.sessionId || next.generation !== current.generation ||
          next.deviceSerial !== current.deviceSerial || next.transport !== current.transport) throw new Error('会话信息已变更');
      return { ...next, mode: current.mode };
    }

    function ready() {
      if (abort.signal.aborted) return;
      autoRetryUntil = 0;
      setPhase('streaming');
      stable ??= setTimeout(() => { failures = 0; }, 5000);
    }

    async function connect() {
      // Defer acquisition past StrictMode's mount/cleanup cycle. A manual
      // reconnect must first release the old lease, never implicitly force it.
      await pendingRelease.current;
      if (abort.signal.aborted) return;
      let current: DeviceControlSession;
      try {
        current = sessionOverride ?? decodeDeviceControlSession(await request(
          '/v2/daily-video/device-control/session', JSON.stringify({ ...target, force }), true));
      } catch (reason) {
        if (abort.signal.aborted) return;
        const code = apiErrorCode(reason);
        if (code === 'DEVICE_CONTROL_OCCUPIED' || code === 'DEVICE_BUSY') {
          setOccupied({ code });
          setPhase('occupied');
        } else fail(controlError(reason));
        return;
      }
      if (abort.signal.aborted) { release(current); return; }
      acquired = current;
      setSession(current);
      heartbeat(current);
      setPhase('connecting');
      let lastError = '';
      while (!abort.signal.aborted) {
        try {
          if (failures) {
            const isAgent = current.transport === 'agent-stream-v1';
            const ms = isAgent ? Math.min(2500, 500 * 2 ** (failures - 1)) : reconnectDelay(failures - 1);
            if (isAgent && performance.now() + ms >= autoRetryUntil) break;
            await new Promise<void>(resolve => { delay = setTimeout(resolve, ms); });
            if (abort.signal.aborted) return;
            stats.reconnect();
            if (isAgent || !sessionReconnectable(current.expiresAt)) {
              current = await refresh(current);
              if (abort.signal.aborted) return;
              setSession(current);
            }
          }
          const host = canvasHost.current;
          if (!host) return shutdown();
          lastError = '';
          if (current.transport === 'agent-stream-v1') {
            const stream = agent.current = new AgentStream();
            const code = await stream.run(current, host, ready, {
              allowDirect,
              onDirect() {
                allowDirect = false; // After peer loss, reconnect via the gateway.
                stats.onDirect();
              },
              onDisplay(width, height, flowControl) {
                stats.onDisplay(width, height, flowControl);
                if (!abort.signal.aborted) setPhase('connecting');
              },
              onBytes: stats.onBytes, onFrame: stats.onFrame, onInput: stats.onInput,
              onLag() { if (!abort.signal.aborted) setPhase('syncing'); },
            });
            if (abort.signal.aborted) return;
            agent.current = undefined;
            if (terminal[code]) return fail(terminal[code]);
          } else {
            await runLegacy(current, host, abort.signal, stats, active => {
              if (abort.signal.aborted) return;
              runtime.current = active;
              if (active) ready();
            }, () => fail(terminal[4001]));
          }
        } catch (reason) {
          if (abort.signal.aborted) return;
          lastError = controlError(reason);
          if ((reason instanceof ApiError && [401, 403, 404, 409].includes(reason.status)) ||
            lastError.includes('WebCodecs') || lastError.includes('会话信息已变更')) return fail(lastError);
        } finally {
          clearTimeout(stable);
          stable = undefined;
        }
        if (abort.signal.aborted) return;
        if (++failures > RECONNECT_MAX_ATTEMPTS) break;
        // The gateway only retains a dropped viewer for 15 seconds.
        if (!autoRetryUntil) autoRetryUntil = performance.now() + 14500;
        setPhase('reconnecting');
      }
      fail(lastError || '连接中断，自动重连失败，请重新连接。');
    }

    const restored = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      setPhase('error');
      setError('页面恢复后需要重新连接。');
    };
    void connect().catch(reason => fail(controlError(reason)));
    window.addEventListener('pagehide', shutdown);
    window.addEventListener('pageshow', restored);
    return () => {
      window.removeEventListener('pagehide', shutdown);
      window.removeEventListener('pageshow', restored);
      shutdown();
    };
  }, [attempt, key, open, rootPath, sessionOverride]);

  return { agent, runtime, canvasHost, meter, phase, occupied, session, error, retry, key };
}

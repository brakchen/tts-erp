import { useEffect, useRef, useState } from 'react';
import { toast } from '@heroui/react';
import { ApiError, requestJson, scheduleReadDelay } from '../../shared/api/client';

interface ReadState<T> { data?: T; loading: boolean; error?: string; blocked?: boolean }

/** One request lifecycle for each independently retryable monitoring region. */
export function useCaptureRead<T>(rootPath: string, path: string | null, decode: (value: unknown) => T, label: string, version = 0) {
  const [attempt, setAttempt] = useState(0);
  const deadline = useRef(0);
  const cooldown = useRef<(() => void) | undefined>(undefined);
  const [state, setState] = useState<ReadState<T>>({ loading: path !== null });
  useEffect(() => () => cooldown.current?.(), []);
  // biome-ignore lint/correctness/useExhaustiveDependencies: version 与 attempt 是外部刷新和重试计数，变化时需要重新读取，函数体内不引用它们的值
  useEffect(() => {
    if (path === null) { setState({ loading: false }); return; }
    if (performance.now() < deadline.current) { setState({ loading: false, blocked: true, error: '请求冷却中，结束后请明确重试。' }); return; }
    const controller = new AbortController(); let current = true;
    setState({ loading: true });
    const pending = toast(`正在读取${label}…`, { isLoading: true, timeout: 0 });
    requestJson<unknown>(rootPath, path, { signal: controller.signal })
      .then(({ data }) => { const decoded = decode(data); if (current) setState({ data: decoded, loading: false }); })
      .catch((error: unknown) => {
        if (!current) return;
        const delay = error instanceof ApiError ? (error.retryAfter ?? 0) * 1000 : 0;
        const message = error instanceof ApiError ? `读取失败（HTTP ${error.status}）${error.requestId ? ` · 请求 ${error.requestId}` : ''}`
          : error instanceof Error ? error.message : '读取失败，请检查网络';
        setState({ loading: false, error: message, blocked: delay > 0 });
        if (delay > 0) {
          deadline.current = Math.max(deadline.current, performance.now() + delay); cooldown.current?.();
          cooldown.current = scheduleReadDelay(() => setState((previous) => ({ ...previous, blocked: false })), deadline.current - performance.now());
        }
      }).finally(() => toast.close(pending));
    return () => { current = false; controller.abort(); toast.close(pending); };
  }, [rootPath, path, decode, label, version, attempt]);
  useEffect(() => {
    if (!state.error || path === null) return;
    const id = toast.danger(`${label}读取失败`, { description: state.error, timeout: 0,
      actionProps: { children: `重试${label}`, isDisabled: state.blocked, onPress: () => setAttempt((value) => value + 1) } });
    return () => toast.close(id);
  }, [state.error, state.blocked, path, label]);
  return { ...state, retry: () => { if (performance.now() >= deadline.current) setAttempt((value) => value + 1); } };
}

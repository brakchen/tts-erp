import { useEffect, useLayoutEffect, useRef } from 'react';
import { toast } from '@heroui/react';

// 嵌套弹窗关闭时，外层 React Aria 观察器可能错过新挂载的 Toast 区域。
// 标记新增的 Toast，确保外层弹窗不会将其重试按钮从辅助功能树中隐藏。
function markToastLayer(node: HTMLSpanElement | null) {
  node?.closest('[data-slot="toast"]')?.setAttribute('data-react-aria-top-layer', 'true');
}

export function toastTitle(title: string) {
  return <span ref={markToastLayer}>{title}</span>;
}

interface PendingRead { id?: string; count: number; timer: ReturnType<typeof setTimeout> }
const pending = new Map<string, PendingRead>();

function schedule(title: string): PendingRead {
  // 快速返回的请求不闪烁，多个读取共享同一个计时器。
  const entry: PendingRead = {
    count: 0,
    timer: setTimeout(() => {
      entry.id = toast(toastTitle(title), { isLoading: true, timeout: 0 });
    }, 150),
  };
  return entry;
}

// 同一资源可能同时出现在列表和弹窗中，最后一个读取结束时再关闭。
export function useLoadingToast(loading: boolean, title: string) {
  useEffect(() => {
    if (!loading) return;
    const entry = pending.get(title) ?? schedule(title);
    pending.set(title, entry);
    entry.count++;
    return () => {
      if (--entry.count === 0) {
        pending.delete(title);
        clearTimeout(entry.timer);
        if (entry.id) toast.close(entry.id);
      }
    };
  }, [loading, title]);
}

// 连续阶段共用一条提示，进度变化时原位更新，结束或卸载时关闭。
export function useProgressToast(title: string, description?: string) {
  const id = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (!title) {
      if (id.current) toast.close(id.current);
      id.current = undefined;
      return;
    }
    const options = { description, isLoading: true, timeout: 0 };
    id.current = id.current
      ? toast.update(id.current, toastTitle(title), options)
      : toast(toastTitle(title), options);
  }, [title, description]);
  useEffect(() => () => {
    if (id.current) toast.close(id.current);
    id.current = undefined;
  }, []);
}

export function ReadCooldown({ message }: { message: string }) {
  useEffect(() => {
    const id = toast.warning(toastTitle(message), { timeout: 0 });
    return () => toast.close(id);
  }, [message]);
  return null;
}

interface ReadToastProps {
  loading?: boolean;
  title: string;
  error?: string | null;
  retry?: () => void;
  retryLabel?: string;
  blocked?: boolean;
}

export function ReadToast({ loading, title, error, retry, retryLabel = '重试', blocked }: ReadToastProps) {
  useLoadingToast(Boolean(loading), title);
  const action = useRef(retry);
  useLayoutEffect(() => {
    action.current = blocked ? undefined : retry;
    return () => { action.current = undefined; };
  }, [retry, blocked]);
  const canRetry = Boolean(retry);
  useEffect(() => {
    if (!error || loading) return;
    const id = toast.danger(toastTitle(title), {
      description: error === title ? undefined : error,
      timeout: 0,
      actionProps: canRetry ? {
        children: retryLabel, isDisabled: blocked,
        onPress: () => { if (!blocked) action.current?.(); },
      } : undefined,
    });
    return () => toast.close(id);
  }, [loading, title, error, canRetry, retryLabel, blocked]);
  return null;
}

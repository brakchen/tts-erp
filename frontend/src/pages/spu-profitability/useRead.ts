import { useMemo, useRef } from 'react';
import { ApiError } from '../../shared/api/client';
import { useRealtimeRead } from '../../shared/realtime';

function spuMessage(error: unknown) {
  if (error instanceof ApiError) {
    if (error.code === 'FX_RATE_UNAVAILABLE') return '汇率数据缺失，无法计算结果';
    if (error.code === 'PRICE_FX_UNAVAILABLE') return '价格币种缺少本次快照可用的汇率，无法计算结果';
    return error.message;
  }
  return undefined;
}

export function useRead<T>(root: string, path: string | null, decode: (value: unknown) => T, revision = 0, interval = 0) {
  const decoder = useRef(decode); decoder.current = decode;
  // biome-ignore lint/correctness/useExhaustiveDependencies: root/path/revision 变化时要换出新的 generation 对象，让旧查询结果失效，函数体内不引用它们
  const generation = useMemo(() => ({}), [root, path, revision]);
  const read = useRealtimeRead<{ generation: object; value: T }>({
    root, path, decode: (value) => ({ generation, value: decoder.current(value) }), revision, intervalMs: interval,
    identity: true, resumeAfterCooldown: true, message: spuMessage,
  });
  return {
    key: path === null ? null : root + path,
    data: read.data?.generation === generation && !read.error ? read.data.value : undefined, error: read.error, loading: read.loading,
    retryAt: read.retryAt, blocked: read.blocked,
  };
}

import { ApiError, requestJson } from '../../shared/api/client';
import { useRealtimeRead } from '../../shared/realtime/useRealtimeRead';

export { requestJson };

export function useRead<T>(root: string, path: string | null, revision: number, decode?: (value: unknown) => T, intervalMs = 10000) {
  return useRealtimeRead<T>({ root, path, revision, decode, intervalMs });
}

export async function command<T>(root: string, path: string, method: string, body?: unknown): Promise<T> {
  const response = await requestJson<T>(root, path, {
    method,
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  return response.data;
}

export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : '请求未完成，请核对当前状态后重试';
}

export function isUncertainWriteResult(error: unknown): boolean {
  return !(error instanceof ApiError) || error.status >= 500 || error.status === 429;
}

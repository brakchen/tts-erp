import { ApiError, requestJson } from '../../shared/api/client';
import { useRealtimeRead } from '../../shared/realtime';
import {
  DecodeError,
  decodeBatches,
  decodeEstimate,
  type Batch,
  type Estimate,
  type EstimateInput,
  type StartInput,
} from './contracts';

const codeMessages: Record<string, string> = {
  ESTIMATE_UNAVAILABLE: '当前工作流暂不支持时长预估。',
  INVALID_GPU_COUNT: '卡数超出允许范围，请重新选择。',
  INVALID_JOB_COUNT: '批次任务数无效，无法计算预计时间。',
  PROVIDER_WORKFLOW_UNSUPPORTED: '所选供应商不支持该批次的工作流版本。',
  WORKFLOW_VERSION_NOT_FOUND: '未找到该批次的工作流版本。',
  PROVIDER_PROFILE_NOT_FOUND: '所选供应商配置不存在或已删除。',
  BATCH_NOT_STARTABLE: '当前批次状态不可启动，请刷新核对。',
  BATCH_ALREADY_COMPLETE: '批次已完成，无需重复启动。',
  BATCH_ALREADY_STARTED: '批次已使用其他配置启动，请刷新核对。',
  EXPLICIT_PAID_CONFIRMATION_REQUIRED: '正式付费批次需要先勾选付费确认。',
  CREDENTIAL_UNAVAILABLE: '供应商凭据不可用，请联系管理员检查配置。',
};

export function errorText(error: unknown): string {
  if (error instanceof DecodeError) return error.message;
  if (error instanceof ApiError) {
    if (error.status === 401) return '会话已过期，请重新登录。';
    if (error.status === 403) return '无权执行此操作。';
    if (error.status === 404) return '记录不存在或已被移除，请刷新列表。';
    if (error.status === 409) return '批次状态已变化，请核对最新状态。';
    if (error.status === 422) return '参数不符合要求，请检查供应商、SKU 和卡数。';
    if (error.status === 429) return '请求过于频繁，请稍后重试。';
    if (typeof error.detail === 'string' && /^[A-Z0-9_: .-]+$/.test(error.detail)) {
      return codeMessages[error.detail] ?? `操作未完成：${error.detail}`;
    }
  }
  return '请求未完成，请稍后重试。';
}

export function isUncertainWriteResult(error: unknown): boolean {
  if (!(error instanceof ApiError)) return true;
  if (error.status >= 500 || error.status === 409) return true;
  return error.status >= 200 && error.status < 300;
}

export function useRead<T>(root: string, path: string | null, revision: number, decode: (value: unknown) => T) {
  const read = useRealtimeRead<T>({ root, path, revision, decode, identity: true, message: errorText });
  return { ...read, retry: read.retry };
}

export async function listBatches(root: string, signal?: AbortSignal): Promise<{ items: Batch[] }> {
  const response = await requestJson<unknown>(root, '/v2/video-generation/batches', { signal }, undefined);
  return decodeBatches(response.data);
}

export async function estimateBatch(root: string, batchId: string, input: EstimateInput, signal?: AbortSignal): Promise<Estimate> {
  const path = `/v2/video-generation/batches/${encodeURIComponent(batchId)}/estimate`;
  const response = await requestJson<unknown>(root, path, { method: 'POST', body: JSON.stringify(input), signal });
  return decodeEstimate(response.data);
}

export async function startBatch(root: string, batchId: string, input: StartInput, signal?: AbortSignal): Promise<void> {
  const path = `/v2/video-generation/batches/${encodeURIComponent(batchId)}/start`;
  await requestJson<unknown>(root, path, { method: 'POST', body: JSON.stringify(input), signal });
}

export interface Batch {
  id: string;
  workflowId: string;
  workflowVersion: number;
  total: number;
  mode: string;
  status: string;
}

export interface ProviderProfile {
  id: string;
  provider: string;
  enabled: boolean;
  areaName?: string;
}

export type Scalar = string | number | null;

export interface Sku {
  skuName: string;
  vmSize: Scalar;
  cpuCore: Scalar;
  memorySize: Scalar;
  sysDiskSize: Scalar;
  maxGpuCount: number;
  price: Scalar;
}

export interface Estimate {
  jobCount: number;
  gpuCount: number;
  benchmarkSeconds: string | number;
  estimatedSeconds: string | number;
  estimatedCompletedAt: string;
  assumptions: unknown;
}

export interface EstimateInput {
  providerProfileId: string;
  skuName: string;
  gpuCount: number;
}

export interface StartInput extends EstimateInput {
  confirmPaid: boolean;
}

export class DecodeError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'DecodeError';
  }
}

export const BENCHMARK_DISCLAIMER = '预计时间不含开机、下载、排队和人工复核。';
export const BENCHMARK_REFERENCE = '参考基准（单卡单任务）：Motion-Sol16 为 233.53 秒，Motion-Sol 为 271.50 秒。';
export const SKU_STOCK_NOTE = 'SKU 规格与价格来自供应商查询结果，不代表实时库存。';

const NON_PENDING_STATUSES = new Set([
  'ACTIVE', 'PAUSED', 'QUEUED', 'SUBMITTING', 'PREPARING', 'RUNNING', 'DISPATCHING',
  'SUCCEEDED', 'COMPLETED', 'FAILED', 'CANCELLED', 'CANCELED', 'TERMINATED', 'TERMINATING',
]);

export const statusLabels: Record<string, string> = {
  PLANNED: '待确认',
  PENDING: '待确认',
  PENDING_CONFIRMATION: '待确认',
  READY: '待确认',
  ACTIVE: '派发中',
  PAUSED: '已暂停',
  QUEUED: '排队中',
  RUNNING: '运行中',
  SUCCEEDED: '已完成',
  FAILED: '失败',
  TERMINATED: '已终止',
};

export function isPendingBatch(batch: Pick<Batch, 'status'>): boolean {
  return !NON_PENDING_STATUSES.has(batch.status.toUpperCase());
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function itemList(value: unknown, label: string): Record<string, unknown>[] {
  if (!isRecord(value) || !Array.isArray(value.items) || !value.items.every(isRecord)) {
    throw new DecodeError(`${label}格式错误，请刷新重试。`);
  }
  return value.items;
}

function textField(row: Record<string, unknown>, key: string): string | null {
  const value = row[key];
  return typeof value === 'string' && value.length > 0 ? value : null;
}

function idField(row: Record<string, unknown>, key: string): string | null {
  const value = row[key];
  if (typeof value === 'string' && value.length > 0) return value;
  if (typeof value === 'number' && Number.isSafeInteger(value)) return String(value);
  return null;
}

function finiteNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string' && value.trim() !== '' && Number.isFinite(Number(value))) return Number(value);
  return null;
}

function scalar(value: unknown): Scalar {
  return typeof value === 'string' || (typeof value === 'number' && Number.isFinite(value)) ? value : null;
}

export function decodeBatches(value: unknown): { items: Batch[] } {
  const items = itemList(value, '批次列表');
  return {
    items: items.map((row) => {
      const id = idField(row, 'id');
      const workflowId = textField(row, 'workflowId');
      const workflowVersion = finiteNumber(row.workflowVersion);
      const total = finiteNumber(row.total);
      const mode = textField(row, 'mode');
      const status = textField(row, 'status');
      if (!id || !workflowId || workflowVersion === null || total === null || !mode || !status) {
        throw new DecodeError('批次列表格式错误，请刷新重试。');
      }
      return { id, workflowId, workflowVersion, total, mode, status };
    }),
  };
}

export function decodeProviders(value: unknown): { items: ProviderProfile[] } {
  const items = itemList(value, '供应商列表');
  return {
    items: items.map((row) => {
      const id = idField(row, 'id');
      const provider = textField(row, 'provider');
      if (!id || !provider || typeof row.enabled !== 'boolean') {
        throw new DecodeError('供应商列表格式错误，请刷新重试。');
      }
      const configArea = isRecord(row.config) && typeof row.config.areaName === 'string' ? row.config.areaName.trim() : '';
      return { id, provider, enabled: row.enabled, ...(configArea ? { areaName: configArea } : {}) };
    }),
  };
}

export function decodeSkus(value: unknown): { items: Sku[]; note?: string } {
  const items = itemList(value, 'SKU 列表');
  const note = isRecord(value) && typeof value.note === 'string' && value.note.trim() ? value.note : undefined;
  return {
    ...(note ? { note } : {}),
    items: items.map((row) => {
      const skuName = textField(row, 'skuName');
      const maxGpuCount = finiteNumber(row.maxGpuCount);
      if (!skuName || maxGpuCount === null || maxGpuCount < 1) {
        throw new DecodeError('SKU 列表格式错误，请刷新重试。');
      }
      return {
        skuName,
        vmSize: scalar(row.vmSize),
        cpuCore: scalar(row.cpuCore),
        memorySize: scalar(row.memorySize),
        sysDiskSize: scalar(row.sysDiskSize),
        maxGpuCount: Math.floor(maxGpuCount),
        price: scalar(row.price),
      };
    }),
  };
}

export function decodeEstimate(value: unknown): Estimate {
  if (!isRecord(value)) throw new DecodeError('预估结果格式错误，请重新计算。');
  const jobCount = finiteNumber(value.jobCount);
  const gpuCount = finiteNumber(value.gpuCount);
  const benchmarkSeconds = finiteNumber(value.benchmarkSeconds);
  const estimatedSeconds = finiteNumber(value.estimatedSeconds);
  if (jobCount === null || gpuCount === null || benchmarkSeconds === null || estimatedSeconds === null
    || typeof value.estimatedCompletedAt !== 'string' || !value.estimatedCompletedAt) {
    throw new DecodeError('预估结果格式错误，请重新计算。');
  }
  return {
    jobCount,
    gpuCount,
    benchmarkSeconds: typeof value.benchmarkSeconds === 'string' ? value.benchmarkSeconds : benchmarkSeconds,
    estimatedSeconds: typeof value.estimatedSeconds === 'string' ? value.estimatedSeconds : estimatedSeconds,
    estimatedCompletedAt: value.estimatedCompletedAt,
    assumptions: value.assumptions,
  };
}

export function assumptionLines(assumptions: unknown): string[] {
  if (typeof assumptions === 'string') return assumptions.trim() ? [assumptions] : [];
  if (Array.isArray(assumptions)) return assumptions.filter((item): item is string => typeof item === 'string' && item.trim().length > 0);
  if (isRecord(assumptions)) {
    return Object.entries(assumptions)
      .filter(([, value]) => typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean')
      .map(([key, value]) => `${key}：${String(value)}`);
  }
  return [];
}

export function scalarText(value: Scalar): string {
  return value === null ? '—' : String(value);
}

export function maxSelectableGpu(sku: Sku | undefined): number {
  if (!sku) return 1;
  return Math.max(1, Math.min(Math.floor(sku.maxGpuCount), 8));
}

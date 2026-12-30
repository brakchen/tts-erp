export interface MediaReference {
  assetId?: string;
  filename?: string;
}

export interface GenerationJob {
  id: string;
  batchId: string;
  status: string;
  attemptId: string | null;
  error: string | null;
  productImage: MediaReference;
  referenceVideo: MediaReference;
}

export interface ProviderResource {
  id: string;
  status: string;
  remoteId: string | null;
  skuName: string;
  error: string | null;
}

export interface Batch {
  id: string;
  workflowId: string;
  workflowVersion: number;
  mode: string;
  status: string;
  total: number;
  counts: Record<string, number>;
  config?: Record<string, unknown>;
  createdAt?: string;
  providerProfileId?: string;
  skuName?: string;
  gpuCount?: number;
  jobs?: GenerationJob[];
  resources?: ProviderResource[];
}

export interface BatchList {
  items: Batch[];
  total: number;
  limit: number;
  offset: number;
}

export interface ProviderProfile {
  id: string;
  provider: string;
  enabled: boolean;
  concurrency: number;
  defaultWorkflows: string[];
  areaName?: string;
}

export interface ProviderList { items: ProviderProfile[] }

export interface Workflow {
  key: string;
  workflowId: string;
  workflowVersion: number;
  providers: string[];
  outputSpec: Record<string, unknown>;
  benchmarkSeconds: number | null;
}

export interface WorkflowList { items: Workflow[] }

export interface Sku {
  skuName: string;
  maxGpuCount: number;
  vmSize: string | number | null;
  price: string | number | null;
}

export interface SkuList {
  items: Sku[];
  note?: string;
}

export interface Estimate {
  jobCount: number;
  gpuCount: number;
  benchmarkSeconds: number;
  estimatedSeconds: number;
  estimatedCompletedAt: string;
  assumptions: string[];
}

export interface QcJob {
  jobId: string;
  name: string;
  nodeId: string | null;
  target: string | null;
  state: string;
  expired: boolean;
  attempts: number;
  created: string;
  result: null | {
    initial: string;
    final: string;
    reason: string;
    seconds: number;
    version: string;
    retained: number;
    rechecked: boolean;
    incidents: { start: number; end: number; reason: string }[];
    error?: string;
  };
}

export interface QcNode {
  nodeId: string;
  name: string;
  enabled: boolean;
  online: boolean;
  seen: string;
  info: { gpu: string; freeMiB: number; pending: number; status: string; version: string };
}

export interface QcDashboard {
  jobs: QcJob[];
  nodes: QcNode[];
  counts: Record<string, number>;
  states: Record<string, number>;
  total: number;
}

export interface QcPreview {
  video?: string;
  source?: string;
  proof?: string;
}

export interface Delivery {
  id: string;
  name: string;
  kind: string;
  sizeBytes: number | null;
  sha256: string;
  downloadEligible: boolean;
  reason?: string;
  webViewLink?: string;
  driveFileId?: string;
  driveId?: string;
}

export interface DeliveryList {
  items: Delivery[];
  total: number;
  limit: number;
  offset: number;
}

export interface ExportResult {
  id: string;
  state: string;
  zip: { fileId: string; sha256: string; webViewLink?: string };
  manifest: { fileId: string; sha256: string; webViewLink?: string };
}

function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('响应格式错误');
  return value as Record<string, unknown>;
}
function text(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback;
}
function nullableText(value: unknown): string | null {
  return typeof value === 'string' ? value : null;
}
function number(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
}
function bool(value: unknown): boolean { return value === true; }
function array(value: unknown): Record<string, unknown>[] {
  if (!Array.isArray(value)) throw new Error('响应列表格式错误');
  return value.map(object);
}
function optionalArray(value: unknown): Record<string, unknown>[] {
  return value === undefined ? [] : array(value);
}
function scalar(value: unknown): string | number | null {
  return typeof value === 'string' || (typeof value === 'number' && Number.isFinite(value)) ? value : null;
}
function mediaReference(value: unknown): MediaReference {
  const row = object(value ?? {});
  return {
    ...(row.assetId !== undefined ? { assetId: text(row.assetId) } : {}),
    ...(row.filename !== undefined ? { filename: text(row.filename) } : {}),
  };
}

export function decodeBatch(value: unknown): Batch {
  const item = object(value);
  return {
    id: text(item.id),
    workflowId: text(item.workflowId),
    workflowVersion: number(item.workflowVersion),
    mode: text(item.mode),
    status: text(item.status),
    total: number(item.total),
    counts: (item.counts ?? {}) as Record<string, number>,
    ...(item.config ? { config: object(item.config) } : {}),
    ...(item.createdAt ? { createdAt: text(item.createdAt) } : {}),
    ...(item.providerProfileId ? { providerProfileId: text(item.providerProfileId) } : {}),
    ...(item.skuName ? { skuName: text(item.skuName) } : {}),
    ...(item.gpuCount !== undefined ? { gpuCount: number(item.gpuCount) } : {}),
    ...(item.jobs !== undefined ? {
      jobs: array(item.jobs).map((job) => ({
        id: text(job.id), batchId: text(job.batchId), status: text(job.status),
        attemptId: nullableText(job.attemptId), error: nullableText(job.error),
        productImage: mediaReference(job.productImage), referenceVideo: mediaReference(job.referenceVideo),
      })),
    } : {}),
    ...(item.resources !== undefined ? {
      resources: array(item.resources).map((resource) => ({
        id: text(resource.id), status: text(resource.status), remoteId: nullableText(resource.remoteId),
        skuName: text(resource.skuName), error: nullableText(resource.error),
      })),
    } : {}),
  };
}

export function decodeBatches(value: unknown): BatchList {
  const row = object(value);
  return {
    items: array(row.items).map(decodeBatch),
    total: number(row.total),
    limit: number(row.limit),
    offset: number(row.offset),
  };
}

export function decodeProviders(value: unknown): ProviderList {
  return {
    items: array(object(value).items).map((item) => {
      const config = item.config && typeof item.config === 'object' && !Array.isArray(item.config) ? object(item.config) : {};
      return {
        id: text(item.id), provider: text(item.provider), enabled: bool(item.enabled),
        concurrency: number(item.concurrency, 1),
        defaultWorkflows: Array.isArray(item.defaultWorkflows) ? item.defaultWorkflows.map(String) : [],
        ...(config.areaName ? { areaName: text(config.areaName) } : {}),
      };
    }),
  };
}

export function decodeWorkflows(value: unknown): WorkflowList {
  return {
    items: array(object(value).items).map((item) => ({
      key: text(item.key), workflowId: text(item.workflowId), workflowVersion: number(item.workflowVersion),
      providers: Array.isArray(item.providers) ? item.providers.map(String) : [],
      outputSpec: (item.outputSpec ?? {}) as Record<string, unknown>,
      benchmarkSeconds: typeof item.benchmarkSeconds === 'number' ? item.benchmarkSeconds : null,
    })),
  };
}

export function decodeSkus(value: unknown): SkuList {
  const row = object(value);
  return {
    items: array(row.items).map((item) => ({
      skuName: text(item.skuName), maxGpuCount: number(item.maxGpuCount, 1),
      vmSize: scalar(item.vmSize), price: scalar(item.price),
    })),
    ...(row.note ? { note: text(row.note) } : {}),
  };
}

export function decodeEstimate(value: unknown): Estimate {
  const row = object(value);
  return {
    jobCount: number(row.jobCount), gpuCount: number(row.gpuCount),
    benchmarkSeconds: number(row.benchmarkSeconds), estimatedSeconds: number(row.estimatedSeconds),
    estimatedCompletedAt: text(row.estimatedCompletedAt),
    assumptions: Array.isArray(row.assumptions) ? row.assumptions.filter((item): item is string => typeof item === 'string') : [],
  };
}

export function decodeQcDashboard(value: unknown): QcDashboard {
  const row = object(value);
  return {
    jobs: array(row.jobs).map((job) => {
      const result = job.result === null || job.result === undefined ? null : object(job.result);
      return {
        jobId: text(job.jobId), name: text(job.name), nodeId: nullableText(job.nodeId),
        target: nullableText(job.target), state: text(job.state), expired: bool(job.expired),
        attempts: number(job.attempts), created: text(job.created),
        result: result ? {
          initial: text(result.initial), final: text(result.final), reason: text(result.reason),
          seconds: number(result.seconds), version: text(result.version), retained: number(result.retained),
          rechecked: bool(result.rechecked),
          incidents: optionalArray(result.incidents).map((incident) => ({
            start: number(incident.start), end: number(incident.end), reason: text(incident.reason),
          })),
          ...(result.error ? { error: text(result.error) } : {}),
        } : null,
      };
    }),
    nodes: array(row.nodes).map((node) => {
      const info = object(node.info ?? {});
      return {
        nodeId: text(node.nodeId), name: text(node.name), enabled: bool(node.enabled), online: bool(node.online),
        seen: text(node.seen),
        info: {
          gpu: text(info.gpu), freeMiB: number(info.freeMiB), pending: number(info.pending),
          status: text(info.status), version: text(info.version),
        },
      };
    }),
    counts: (row.counts ?? {}) as Record<string, number>,
    states: (row.states ?? {}) as Record<string, number>,
    total: number(row.total),
  };
}

export function decodeQcPreview(value: unknown): QcPreview {
  const row = object(value);
  return {
    ...(row.video ? { video: text(row.video) } : {}),
    ...(row.source ? { source: text(row.source) } : {}),
    ...(row.proof ? { proof: text(row.proof) } : {}),
  };
}

export function decodeDownloads(value: unknown): DeliveryList {
  const row = object(value);
  return {
    items: array(row.items).map((item) => ({
      id: text(item.id), name: text(item.name), kind: text(item.kind),
      sizeBytes: typeof item.sizeBytes === 'number' ? item.sizeBytes : null,
      sha256: text(item.sha256), downloadEligible: bool(item.downloadEligible),
      ...(item.reason ? { reason: text(item.reason) } : {}),
      ...(item.webViewLink ? { webViewLink: text(item.webViewLink) } : {}),
      ...(item.driveFileId ? { driveFileId: text(item.driveFileId) } : {}),
      ...(item.driveId ? { driveId: text(item.driveId) } : {}),
    })),
    total: number(row.total), limit: number(row.limit), offset: number(row.offset),
  };
}

function exportFile(value: unknown) {
  const row = object(value);
  return {
    fileId: text(row.fileId), sha256: text(row.sha256),
    ...(row.webViewLink ? { webViewLink: text(row.webViewLink) } : {}),
  };
}

export function decodeExport(value: unknown): ExportResult {
  const row = object(value);
  return {
    id: text(row.id), state: text(row.state),
    zip: exportFile(row.zip), manifest: exportFile(row.manifest),
  };
}

export const batchStatusLabels: Record<string, string> = {
  PLANNED: '待派发', ACTIVE: '执行中', SUCCEEDED: '已完成', FAILED: '失败',
  CANCELLED: '已取消', TERMINATED: '已终止', TERMINATING: '终止中',
};

export const jobStatusLabels: Record<string, string> = {
  PLANNED: '待派发', QUEUED: '排队中', PREPARING: '准备中', RUNNING: '生成中',
  SUCCEEDED: '已生成', FAILED: '失败', CANCELLED: '已取消', DEFERRED: '已延后',
};

export const qcStateLabels: Record<string, string> = {
  queued: '排队中', running: '检测中', done: '完成', error: '处理失败', expired: '租约过期',
};

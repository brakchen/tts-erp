/** Daily workflow projections. Counts, labels and allowed actions are server decisions. */
export type Count = number | string;
export interface Counts {
  planned: Count; sending: Count; submitted: Count; submittedUnconfirmed: Count; publishedVerified: Count;
  failedUnsubmitted: Count; blocked: Count; unknown: Count;
  musicExceptions: Count; musicUnknown: Count;
}
export interface Batch {
  batchId: string; businessDate: string; timezone: string; storeLabels: string[];
  rowVersion: Count; status: string; statusLabel: string; stageLabel: string;
  policyVersion: string; counts: Counts;
  closeout: { status: string; label: string }; allowedActions: string[];
  updatedAt: string; nextActionAt: string | null;
}
export interface Notification {
  status: string; statusLabel: string; lastAttemptAt: string | null;
  nextAttemptAt: string | null; lastSuccessAt: string | null;
}
export interface Hold {
  incidentId: string; batchId: string; rowVersion: Count; deviceLabel: string;
  deviceSerialMasked: string; reasonLabel: string;
  status: string; statusLabel: string; detectedAt: string; acknowledgedAt: string | null;
  recheckRequestedAt: string | null; lastExecutorSeenAt: string | null;
  notification: Notification; allowedActions: string[];
}
export interface Resource {
  resourceId: string; label: string; deviceSerialMasked: string; statusLabel: string;
  pauseReason: string | null; activeTaskLabel: string | null; closeoutStatusLabel: string;
  lastExecutorSeenAt: string | null; lastHeartbeatAt: string | null;
}
export interface Video {
  videoId: string; productId: string; filename: string;
  deviceLabel: string; stageLabel: string; submissionStatusLabel: string;
  platformStatusLabel: string; musicStatusLabel: string;
  reasonLabel: string | null; lastEvidenceAt: string | null;
}
export interface Page<T> { items: T[]; nextCursor: string | null; serverTime: string }

const invalid = (): never => { throw new Error('每日任务响应格式错误'); };
const object = (value: unknown): Record<string, unknown> => value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : invalid();
const text = (value: unknown): string => typeof value === 'string' ? value : invalid();
const nullable = (value: unknown): string | null => value === null ? null : text(value);
const identity = (value: unknown): string => { const result = text(value); return /^[a-zA-Z0-9:_-]{1,128}$/.test(result) ? result : invalid(); };
const count = (value: unknown): Count => (typeof value === 'number' && Number.isSafeInteger(value) && value >= 0) || (typeof value === 'string' && /^(0|[1-9]\d*)$/.test(value)) ? value : invalid();
const array = <T,>(value: unknown, decode: (item: unknown) => T): T[] => Array.isArray(value) ? value.map(decode) : invalid();
function counts(value: unknown): Counts {
  const row = object(value);
  return { planned: count(row.planned), sending: count(row.sending), submitted: count(row.submitted), submittedUnconfirmed: count(row.submittedUnconfirmed),
    publishedVerified: count(row.publishedVerified), failedUnsubmitted: count(row.failedUnsubmitted),
    blocked: count(row.blocked), unknown: count(row.unknown), musicExceptions: count(row.musicExceptions), musicUnknown: count(row.musicUnknown) };
}
export function decodeBatch(value: unknown): Batch {
  const row = object(value); const closeout = object(row.closeout);
  return { batchId: identity(row.batchId), businessDate: text(row.businessDate), timezone: text(row.timezone), storeLabels: array(row.storeLabels, text),
    rowVersion: count(row.rowVersion), status: text(row.status), statusLabel: text(row.statusLabel), stageLabel: text(row.stageLabel),
    policyVersion: text(row.policyVersion), counts: counts(row.counts),
    closeout: { status: text(closeout.status), label: text(closeout.label) }, allowedActions: array(row.allowedActions, text),
    updatedAt: text(row.updatedAt), nextActionAt: nullable(row.nextActionAt) };
}
export function decodeHold(value: unknown): Hold {
  const row = object(value); const notice = object(row.notification);
  return { incidentId: identity(row.incidentId), batchId: identity(row.batchId), rowVersion: count(row.rowVersion), deviceLabel: text(row.deviceLabel),
    deviceSerialMasked: text(row.deviceSerialMasked), reasonLabel: text(row.reasonLabel),
    status: text(row.status), statusLabel: text(row.statusLabel), detectedAt: text(row.detectedAt), acknowledgedAt: nullable(row.acknowledgedAt),
    recheckRequestedAt: nullable(row.recheckRequestedAt), lastExecutorSeenAt: nullable(row.lastExecutorSeenAt), allowedActions: array(row.allowedActions, text),
    notification: { status: text(notice.status), statusLabel: text(notice.statusLabel), lastAttemptAt: nullable(notice.lastAttemptAt),
      nextAttemptAt: nullable(notice.nextAttemptAt), lastSuccessAt: nullable(notice.lastSuccessAt) } };
}
export function decodeResource(value: unknown): Resource {
  const row = object(value);
  return { resourceId: identity(row.resourceId), label: text(row.label), deviceSerialMasked: text(row.deviceSerialMasked), statusLabel: text(row.statusLabel),
    pauseReason: nullable(row.pauseReason), activeTaskLabel: nullable(row.activeTaskLabel), closeoutStatusLabel: text(row.closeoutStatusLabel),
    lastExecutorSeenAt: nullable(row.lastExecutorSeenAt), lastHeartbeatAt: nullable(row.lastHeartbeatAt) };
}
export function decodeVideo(value: unknown): Video {
  const row = object(value);
  return { videoId: identity(row.videoId), productId: text(row.productId), filename: text(row.filename),
    deviceLabel: text(row.deviceLabel), stageLabel: text(row.stageLabel), submissionStatusLabel: text(row.submissionStatusLabel),
    platformStatusLabel: text(row.platformStatusLabel), musicStatusLabel: text(row.musicStatusLabel),
    reasonLabel: nullable(row.reasonLabel), lastEvidenceAt: nullable(row.lastEvidenceAt) };
}
function page<T>(value: unknown, decode: (item: unknown) => T): Page<T> {
  const row = object(value); return { items: array(row.items, decode), nextCursor: nullable(row.nextCursor), serverTime: text(row.serverTime) };
}
export const decodeBatches = (value: unknown) => page(value, decodeBatch);
export const decodeHolds = (value: unknown) => page(value, decodeHold);
export const decodeResources = (value: unknown) => page(value, decodeResource);
export const decodeVideos = (value: unknown) => page(value, decodeVideo);

interface InventoryCounts {
  expected: number | null; confirmed: number | null; pendingVerification: number | null; unsent: number | null;
  spuCount: number | null; progress: {percent: number} | null;
}
export interface ShopRow extends InventoryCounts {
  shopPk: number; shopName: string; scanState: string; workState: string; hasException: boolean;
  primaryReason: {code: string; label: string} | null;
  devices: {bound: number; enabled: number; online: number; participating: number; withWork: number};
  closeout: {done: number; total: number; failed: number};
}
export interface DailyOverview {
  businessDate: string; batchId: string | null; mode: string; startState: string; updatedAt: string;
  shops: ShopRow[]; knownExpected: number; unscanned: number;
}
export interface AccountRun extends InventoryCounts {slot: number; username: string}
export interface DeviceRun extends InventoryCounts {
  deviceSerial: string; machineLabel: string; machineIndex: number; accounts: AccountRun[];
  current: {online: boolean; enabled: boolean} | null;
}
export interface InventoryItem {
  publicationKey: string; productId: string; relativePath: string; deviceSerial: string | null;
  expectedAccount: string | null; bucket: string; issueCode: string | null; platformVideoId: string | null;
  verifiedAt?: string | null; evidenceRefs?: string[];
  musicStatus: string | null; deviceOrder: number | null;
}

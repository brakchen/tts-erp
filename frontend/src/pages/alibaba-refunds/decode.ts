type Nullable = string | null;
type Related = { refundId: string; titleType: Nullable; capturedAt: Nullable };
export type Refund = Related & {
  accountId: string; orderId: Nullable; productTitle: Nullable; sellerName: Nullable;
  itemCount: number | null; kindCount: number | null; sameOrderCount: number;
  pickup: { date: string; start: string; end: string } | null;
};
type Summary = { today: number; older: number; all: number; unknown: number; lastCapturedAt: Nullable; lastCreatedAt: Nullable };
type List = { asOf: string; accounts: string[]; statusOptions: string[]; summary: Summary; records: Refund[]; total: number; orderTotal: number; offset: number; limit: number };
type Detail = { asOf: string | null; record: Refund & { detailUrl: Nullable }; related: Related[]; order: { statusLabel: Nullable; orderedAt: Nullable; hasDetail: boolean } | null };
export const results = { parseError: '解析失败', empty: '空页', processed: '已处理', unknown: '信息不足' };
type Event = { accountId: string; capturedAt: Nullable; receivedAt: Nullable; rowsWritten: number | null; result: keyof typeof results };

const obj = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
const text = (v: unknown): v is string => typeof v === 'string';
const nullable = (v: unknown) => v === null || text(v);
const count = (v: unknown) => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0;
const optional = (v: unknown) => v === null || count(v);
const time = (v: unknown) => text(v) && Number.isFinite(Date.parse(v));
const date = (v: unknown) => v === null || time(v);
const related = (v: unknown) => obj(v) && text(v.refundId) && !!v.refundId && nullable(v.titleType) && date(v.capturedAt);
const refund = (v: unknown) => obj(v) && related(v) && text(v.accountId) && !!v.accountId &&
  nullable(v.orderId) && nullable(v.productTitle) && nullable(v.sellerName) &&
  optional(v.itemCount) && optional(v.kindCount) && count(v.sameOrderCount) &&
  (v.pickup === null || (obj(v.pickup) && text(v.pickup.date) && text(v.pickup.start) && text(v.pickup.end)));
function invalid(): never { throw new Error('退款核对响应格式错误'); }
function envelope(v: unknown) {
  if (!obj(v) || v.code !== 0 || !obj(v.data)) invalid();
  return v.data;
}
export function decodeList(v: unknown): List {
  const d = envelope(v), s = d.summary;
  if (!time(d.asOf) || !obj(s) || ![s.today,s.older,s.all,s.unknown,d.total,d.orderTotal,d.offset,d.limit].every(count) ||
    !date(s.lastCapturedAt) || !date(s.lastCreatedAt) || !Array.isArray(d.accounts) || !d.accounts.every(text) ||
    !Array.isArray(d.statusOptions) || !d.statusOptions.every(text) || !Array.isArray(d.records) || !d.records.every(refund)) invalid();
  return d as List;
}
export function decodeDetail(v: unknown, headers?: Headers): Detail {
  const d = envelope(v), o = d.order, r = d.record;
  if (!obj(r) || !refund(r) || !(r.detailUrl === null || (text(r.detailUrl) && /^https:\/\/dispute\.1688\.com(:443)?([/?#]|$)/i.test(r.detailUrl))) ||
    !Array.isArray(d.related) || !d.related.every(related) ||
    !(o === null || (obj(o) && nullable(o.statusLabel) && date(o.orderedAt) && typeof o.hasDetail === 'boolean'))) invalid();
  const asOf = headers?.get('X-Refund-As-Of');
  return { ...d, asOf: time(asOf) ? asOf : null } as Detail;
}
export function decodeLogs(v: unknown): Event[] {
  const d = envelope(v);
  if (!time(d.asOf) || !Array.isArray(d.events) || !d.events.every(e => obj(e) && text(e.accountId) &&
    date(e.receivedAt) && date(e.capturedAt) && optional(e.rowsWritten) && text(e.result) && Object.hasOwn(results,e.result))) invalid();
  return d.events as Event[];
}

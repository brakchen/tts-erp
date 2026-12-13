export const ALL_SHOPS = 'all';
export type Profile = 'spu-roi' | 'focused-spus';
export type ListingStatus = 'all' | 'listed' | 'delisted';
export type AdDeliveryFilter = 'all' | 'active' | 'inactive';
export const LISTING_STATUS_OPTIONS: { value: ListingStatus; label: string }[] = [{ value: 'all', label: '全部' }, { value: 'listed', label: '上架' }, { value: 'delisted', label: '下架' }];
export const AD_DELIVERY_OPTIONS: { value: AdDeliveryFilter; label: string }[] = [{ value: 'all', label: '全部' }, { value: 'active', label: '投广中' }, { value: 'inactive', label: '未投广' }];
export function parseListingStatus(value: string): ListingStatus { return LISTING_STATUS_OPTIONS.some((option) => option.value === value) ? value as ListingStatus : 'all'; }
export function parseAdDelivery(value: string): AdDeliveryFilter { return AD_DELIVERY_OPTIONS.some((option) => option.value === value) ? value as AdDeliveryFilter : 'all'; }
export interface Query {
  shopPk: string; spuIds: string[]; wStart: string; wEnd: string; datesTouched: boolean;
  listingStatus: ListingStatus; adDelivery: AdDeliveryFilter; limit: number; offset: number; sort: string; order: 'asc' | 'desc';
  projectionLookbackDays: 30 | 90;
}
export const REPORTING_TIME_ZONE = 'Asia/Ho_Chi_Minh';
export const preferenceKey = (profile: Profile) => `tts-erp:${profile}:preferences:v1`;
export function parseIds(raw: string): string[] { return [...new Set(raw.replaceAll('，', ',').split(/[\s,]+/).map((value) => value.trim()).filter(Boolean))]; }
export function readPreferences(profile: Profile): Record<string, unknown> {
  try { const value: unknown = JSON.parse(localStorage.getItem(preferenceKey(profile)) ?? '{}'); return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}; } catch { return {}; }
}
export function initialQuery(profile: Profile, search: string, saved: Record<string, unknown> = {}): Query {
  const params = new URLSearchParams(search);
  const explicitDates = params.has('w_start') || params.has('w_end');
  const text = (value: unknown) => typeof value === 'string' ? value : '';
  const datesValid = (!saved.wStart || /^\d{4}-\d{2}-\d{2}$/.test(text(saved.wStart))) && (!saved.wEnd || /^\d{4}-\d{2}-\d{2}$/.test(text(saved.wEnd))) && (!saved.wStart || !saved.wEnd || text(saved.wStart) <= text(saved.wEnd));
  const touched = saved.datesTouched === true && datesValid;
  const shopPk = profile === 'spu-roi' && params.get('scope') === 'all' ? ALL_SHOPS : params.has('shop_pk') ? params.get('shop_pk')! : text(saved.shopPk);
  const sort = typeof saved.sort === 'string' && sortable.has(saved.sort) ? saved.sort : 'roi_real';
  return {
    shopPk,
    spuIds: profile === 'spu-roi' && shopPk !== ALL_SHOPS ? parseIds(params.get('spu_ids') ?? '') : [],
    wStart: explicitDates ? params.get('w_start') ?? '' : touched ? text(saved.wStart) : '',
    wEnd: explicitDates ? params.get('w_end') ?? '' : touched ? text(saved.wEnd) : '',
    datesTouched: explicitDates || touched,
    // 上架状态与投广状态每次进入页面都从「全部」开始：旧的勾选式偏好不再恢复。
    listingStatus: 'all', adDelivery: 'all',
    limit: [50, 100, 200].includes(Number(saved.limit)) ? Number(saved.limit) : 100,
    offset: 0, sort: shopPk === ALL_SHOPS && /Price(Mean|Median)$/.test(sort) ? 'roi_real' : sort,
    order: saved.order === 'desc' ? 'desc' : 'asc', projectionLookbackDays: saved.projectionLookbackDays === 90 ? 90 : 30,
  };
}
export const sortable = new Set(['roi_real', 'spend', 'ad_system_actual_roi', 'ad_system_breakeven_roi', 'effective_sales', 'total_orders', 'effective_order_count', 'effective_order_rate', 'cancel_rate', 'strict_full_loss_rate', 'net_profit', 'purchasePriceMean', 'purchasePriceMedian', 'originalSalePriceMean', 'originalSalePriceMedian', 'paidPriceMean', 'paidPriceMedian']);
export function reportingDate(now: Date): string {
  const timeZone = REPORTING_TIME_ZONE;
  const parts = new Intl.DateTimeFormat('en-CA', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(now);
  return ['year', 'month', 'day'].map((kind) => parts.find((part) => part.type === kind)!.value).join('-');
}
export function datePresets(today: string | null): { id: string; label: string; start: string; end: string }[] {
  if (!today) return [];
  const end = shiftDay(today, -1);
  const options = [{ id: '1', label: '昨天', start: end, end }, { id: '7', label: '近 7 天', start: shiftDay(end, -6), end }, { id: '30', label: '近 30 天', start: shiftDay(end, -29), end }, { id: 'month', label: '本月', start: end.slice(0, 8) + '01', end }, { id: 'all', label: '不限', start: '', end: '' }];
  const month = options.find((option) => option.id === 'month')!;
  return options.filter((option) => option.id === 'month' || option.start !== month.start || option.end !== month.end);
}
export function shiftDay(day: string, days: number): string {
  const [year, month, date] = day.split('-').map(Number);
  return new Date(Date.UTC(year, month - 1, date + days)).toISOString().slice(0, 10);
}
export function queryParams(q: Query, focused: boolean): URLSearchParams {
  const params = new URLSearchParams({ shop_pk: q.shopPk, limit: String(q.limit), offset: String(q.offset), sort: q.sort, order: q.order, listed_only: String(q.listingStatus === 'listed'), delisted_only: String(q.listingStatus === 'delisted'), ad_delivery: q.adDelivery });
  params.set('projection_lookback_days', String(q.projectionLookbackDays));
  params.set('profit_basis', focused ? 'model_projection' : 'model');
  if (!focused && !q.wStart && !q.wEnd) params.set('through_yesterday', 'true');
  if (!focused && q.shopPk === ALL_SHOPS) { params.delete('shop_pk'); params.set('scope', 'all'); }
  if (focused) params.set('scope', 'focused'); else if (q.shopPk !== ALL_SHOPS && q.spuIds.length) params.set('spu_ids', q.spuIds.join(','));
  if (q.wStart) params.set('w_start', q.wStart); if (q.wEnd) params.set('w_end', q.wEnd);
  return params;
}
export function persistQuery(profile: Profile, q: Query) {
  try { const { shopPk, wStart, wEnd, datesTouched, limit, sort, order, projectionLookbackDays } = q; localStorage.setItem(preferenceKey(profile), JSON.stringify({ shopPk, wStart, wEnd, datesTouched, limit, sort, order, projectionLookbackDays })); } catch { /* Storage is optional. */ }
}

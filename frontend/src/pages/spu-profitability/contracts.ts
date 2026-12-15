import { decodeShopAlias } from '../../shared/shop-name';
import { decodeForecastQuality, type ForecastQuality } from '../../shared/forecast-quality';
export type RecordValue = Record<string, unknown>;
export interface Shop { id: string; shop_id: string; account_name: string | null; shop_alias?: string | null; region: string | null }
export interface Option { spu_id: string; title: string | null; status: string | null }
export interface ProfitRow extends RecordValue { spu_pk: string; spu_id: string; title: string | null; status: string | null; main_image_url: string | null; forecast_quality?: ForecastQuality }
export interface Overview { items: ProfitRow[]; total: number; totals: RecordValue & { forecast_quality?: ForecastQuality }; meta: RecordValue }
export function record(value: unknown): RecordValue { if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('服务器返回的数据结构不完整'); return value as RecordValue; }
export function optionalRecord(value: unknown): RecordValue { return value && typeof value === 'object' && !Array.isArray(value) ? value as RecordValue : {}; }
export function identity(value: unknown): string { if (typeof value === 'string' && value || typeof value === 'number' && Number.isSafeInteger(value)) return String(value); throw new Error('服务器未提供有效标识'); }
export function text(value: unknown): string { return value === null || value === undefined || value === '' ? '—' : ['string', 'number', 'boolean'].includes(typeof value) ? String(value) : '—'; }
export function array(value: unknown): unknown[] { if (!Array.isArray(value)) throw new Error('服务器未提供列表'); return value; }
export function decodeShops(value: unknown): Shop[] { return array(value).map((item) => { const r = record(item); return { id: identity(r.id), shop_id: identity(r.shop_id), shop_alias: decodeShopAlias(r.shop_alias), account_name: typeof r.account_name === 'string' ? r.account_name : null, region: typeof r.region === 'string' ? r.region : null }; }); }
export function decodeOptions(value: unknown): Option[] { return array(value).map((item) => { const r = record(item); return { spu_id: identity(r.spu_id), title: typeof r.title === 'string' ? r.title : null, status: typeof r.status === 'string' ? r.status : null }; }); }
export function decodeOverview(value: unknown): Overview {
  const r = record(value); const total = Number(r.total); if (!Number.isSafeInteger(total) || total < 0) throw new Error('服务器未提供总条数');
  return { items: array(r.items).map((item) => { const row = record(item); return { ...row, spu_pk: identity(row.spu_pk), spu_id: identity(row.spu_id), title: typeof row.title === 'string' ? row.title : null, status: typeof row.status === 'string' ? row.status : null, main_image_url: typeof row.main_image_url === 'string' ? row.main_image_url : null }; }), total, totals: record(r.totals), meta: record(r.meta) };
}

function validateForecastQuality(data: Overview) {
  decodeForecastQuality(data.totals.forecast_quality);
  for (const row of data.items) decodeForecastQuality(row.forecast_quality);
}

/** Only projected profit changes on focused SPUs. Never display an old sample estimate as V15. */
export function decodeFocusedOverview(value: unknown): Overview {
  const data = decodeOverview(value);
  if (data.meta.profit_basis === 'model_projection') {
    validateForecastQuality(data);
    return data;
  }
  const unavailable = { projected_net_profit: null, forecast_quality: undefined };
  return {
    ...data,
    totals: { ...data.totals, ...unavailable },
    items: data.items.map(row => ({ ...row, ...unavailable })),
  };
}

/** During a rolling release a legacy response must not be presented as V15. */
export function decodeModelOverview(value: unknown): Overview {
  const data = decodeOverview(value);
  if (data.meta.profit_basis === 'model') {
    validateForecastQuality(data);
    // The earlier model response mixed sample-based net revenue with V15 profit.
    // Only the new breakdown carries revenue and costs for the same set of orders.
    if (!('projected_cogs_total' in data.totals)) {
      return { ...data, totals: { ...data.totals, projected_net_revenue: null } };
    }
    return data;
  }
  const missing = { net_profit: null, profit_status: 'unavailable' };
  return {
    ...data,
    totals: { ...data.totals, ...missing, current_net_profit: null, projected_net_profit: null,
      projected_net_revenue: null, projected_cogs_total: null, forecast_ad_spend: null, forecast_quality: undefined },
    items: data.items.map(row => ({ ...row, ...missing })),
  };
}

/** Standard table responses deliberately omit dashboard totals. */
export function decodeListing(value: unknown): Overview {
  const r = record(value);
  return decodeOverview({ ...r, totals: {} });
}

interface ExpectedReport {
  kind: 'shop' | 'focused' | 'all';
  shopPk: string | null;
  start: string;
  end: string;
}
export function decodeReportV2(value: unknown, expected: ExpectedReport): Overview {
  const data = decodeOverview(value);
  const scope = record(data.meta.reportScope);
  const window = record(data.meta.window);
  const count = (n: unknown): n is number => typeof n === 'number' && Number.isSafeInteger(n) && n >= 0;
  const focused = expected.kind === 'focused';
  if (scope.version !== 2 || scope.kind !== expected.kind || scope.shopPk !== expected.shopPk ||
      data.meta.profit_basis !== 'model' || !count(scope.baseCount) ||
      (expected.kind === 'all' ? scope.focusedCount !== null : !count(scope.focusedCount)) ||
      (focused ? scope.baseCount !== scope.focusedCount || !count(scope.idleCount) ||
       scope.idleCount > scope.baseCount : scope.idleCount !== null) ||
      scope.emptyFocus !== (focused && scope.focusedCount === 0) ||
      (window.start ?? '') !== expected.start ||
      (window.end ?? '') !== expected.end) {
    throw new Error('报表范围或日期不匹配，请刷新重试');
  }
  if (scope.emptyFocus) {
    if (data.total || data.items.length || Object.keys(data.totals).length) throw new Error('空名单数据异常');
    return data;
  }
  for (const row of data.items) {
    if (typeof row.hasActivity !== 'boolean' ||
        (expected.kind === 'all' ? row.isFocused !== null : typeof row.isFocused !== 'boolean') ||
        (focused && !row.isFocused)) throw new Error('明细范围不匹配');
  }
  if (!data.totals.forecast_quality || data.items.some(row => !row.forecast_quality)) {
    throw new Error('报表缺少预测覆盖信息，请刷新重试');
  }
  return decodeModelOverview(value);
}

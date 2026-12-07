import { decodeShopAlias } from '../../shared/shop-name';

/** Server-computed decimal, already formatted to 4 dp; never recompute finance here. */
export type DecimalText = string | null;

export interface CockpitRange {
  start: string | null;
  end: string | null;
  days: number;
  preset: string;
  timezone: string;
  timezone_source: string;
  previous_start: string | null;
  previous_end: string | null;
}

export interface CockpitTotals {
  gmv: DecimalText;
  sales: DecimalText;
  net_revenue: DecimalText;
  net_profit: DecimalText;
  ad_spend: DecimalText;
  roi_real: DecimalText;
  order_count: number;
  refund_rate: DecimalText;
  spu_count: number;
}

export interface CockpitPrevious {
  gmv: DecimalText;
  order_count: number;
  ad_spend: DecimalText;
}

export interface CockpitSeriesPoint {
  date: string;
  gmv: DecimalText;
  order_count: number;
  ad_spend: DecimalText;
  net_profit: DecimalText;
  roi_real: DecimalText;
  roi_breakeven: DecimalText;
  ad_system_actual_roi: DecimalText;
  ad_system_breakeven_roi: DecimalText;
}

export interface CockpitShopRow {
  shop_pk: number;
  shop_id: string;
  account_name: string | null;
  shop_alias: string | null;
  region: string | null;
  gmv: DecimalText;
  order_count: number;
  ad_spend: DecimalText;
}

export interface CockpitSpuRow {
  spu_pk: number;
  spu_id: string | null;
  title: string | null;
  shop_pk: number | null;
  shop_id: string | null;
  shop_name: string | null;
  net_profit: DecimalText;
  gmv: DecimalText;
  ad_spend: DecimalText;
  roi_real: DecimalText;
  refund_rate: DecimalText;
  order_count: number;
}

export interface CockpitPayload {
  range: CockpitRange;
  scope: { shop_pk: number | null; shop_count: number };
  currency: { display: string; usd_cny: string; vnd_cny: string; as_of: string };
  totals: CockpitTotals;
  previous: CockpitPrevious | null;
  series: CockpitSeriesPoint[];
  shops: CockpitShopRow[];
  top_spus: CockpitSpuRow[];
}

export interface ShopOption {
  id: number;
  shop_id: string;
  account_name: string | null;
  shop_alias: string | null;
  region: string | null;
  platform: string;
}

function invalid(): never {
  throw new Error('数据格式不符合约定');
}
function object(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : invalid();
}
function array<T>(value: unknown, item: (entry: unknown) => T): T[] {
  return Array.isArray(value) ? value.map(item) : invalid();
}
function text(value: unknown): string {
  return typeof value === 'string' ? value : invalid();
}
function nullableText(value: unknown): string | null {
  return value === null || value === undefined ? null : text(value);
}
function decimalText(value: unknown): DecimalText {
  return value === null || value === undefined
    ? null
    : typeof value === 'string' && /^-?\d+(\.\d+)?$/.test(value)
      ? value
      : typeof value === 'number' && Number.isFinite(value)
        ? String(value)
        : invalid();
}
/** Strict sibling of decimalText: a missing field breaks the contract, it is not a null sample. */
function requiredDecimalText(value: unknown): DecimalText {
  return value === undefined ? invalid() : decimalText(value);
}
function count(value: unknown): number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
    ? value
    : invalid();
}
function identity(value: unknown): number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0
    ? value
    : invalid();
}

function decodeRange(value: unknown): CockpitRange {
  const row = object(value);
  return {
    start: nullableText(row.start),
    end: nullableText(row.end),
    days: count(row.days),
    preset: text(row.preset),
    timezone: text(row.timezone),
    timezone_source: text(row.timezone_source),
    previous_start: nullableText(row.previous_start),
    previous_end: nullableText(row.previous_end),
  };
}

function decodeTotals(value: unknown): CockpitTotals {
  const row = object(value);
  return {
    gmv: decimalText(row.gmv),
    sales: decimalText(row.sales),
    net_revenue: decimalText(row.net_revenue),
    net_profit: decimalText(row.net_profit),
    ad_spend: decimalText(row.ad_spend),
    roi_real: decimalText(row.roi_real),
    order_count: count(row.order_count),
    refund_rate: decimalText(row.refund_rate),
    spu_count: count(row.spu_count),
  };
}

export function decodeSeriesPoint(value: unknown): CockpitSeriesPoint {
  const row = object(value);
  return {
    date: text(row.date),
    gmv: decimalText(row.gmv),
    order_count: count(row.order_count),
    ad_spend: decimalText(row.ad_spend),
    net_profit: decimalText(row.net_profit),
    roi_real: requiredDecimalText(row.roi_real),
    roi_breakeven: requiredDecimalText(row.roi_breakeven),
    ad_system_actual_roi: requiredDecimalText(row.ad_system_actual_roi),
    ad_system_breakeven_roi: requiredDecimalText(row.ad_system_breakeven_roi),
  };
}

function decodeShopRow(value: unknown): CockpitShopRow {
  const row = object(value);
  return {
    shop_pk: identity(row.shop_pk),
    shop_id: text(row.shop_id),
    account_name: nullableText(row.account_name),
    shop_alias: decodeShopAlias(row.shop_alias),
    region: nullableText(row.region),
    gmv: decimalText(row.gmv),
    order_count: count(row.order_count),
    ad_spend: decimalText(row.ad_spend),
  };
}

function decodeSpuRow(value: unknown): CockpitSpuRow {
  const row = object(value);
  return {
    spu_pk: identity(row.spu_pk),
    spu_id: nullableText(row.spu_id),
    title: nullableText(row.title),
    shop_pk: row.shop_pk === null || row.shop_pk === undefined ? null : identity(row.shop_pk),
    shop_id: nullableText(row.shop_id),
    shop_name: nullableText(row.shop_name),
    net_profit: decimalText(row.net_profit),
    gmv: decimalText(row.gmv),
    ad_spend: decimalText(row.ad_spend),
    roi_real: decimalText(row.roi_real),
    refund_rate: decimalText(row.refund_rate),
    order_count: count(row.order_count),
  };
}

function decodePrevious(value: unknown): CockpitPrevious | null {
  if (value === null || value === undefined) return null;
  const row = object(value);
  return {
    gmv: decimalText(row.gmv),
    order_count: count(row.order_count),
    ad_spend: decimalText(row.ad_spend),
  };
}

export function decodeCockpit(value: unknown): CockpitPayload {
  const row = object(value);
  const scope = object(row.scope);
  const currency = object(row.currency);
  return {
    range: decodeRange(row.range),
    scope: {
      shop_pk: scope.shop_pk === null || scope.shop_pk === undefined ? null : identity(scope.shop_pk),
      shop_count: count(scope.shop_count),
    },
    currency: {
      display: text(currency.display),
      usd_cny: text(currency.usd_cny),
      vnd_cny: text(currency.vnd_cny),
      as_of: text(currency.as_of),
    },
    totals: decodeTotals(row.totals),
    previous: decodePrevious(row.previous),
    series: array(row.series, decodeSeriesPoint),
    shops: array(row.shops, decodeShopRow),
    top_spus: array(row.top_spus, decodeSpuRow),
  };
}

export function decodeShopOptions(value: unknown): ShopOption[] {
  return array(value, (entry) => {
    const row = object(entry);
    const platform = text(row.platform);
    return {
      id: identity(row.id),
      shop_id: text(row.shop_id),
      account_name: nullableText(row.account_name),
      shop_alias: decodeShopAlias(row.shop_alias),
      region: nullableText(row.region),
      platform,
    };
  });
}

export function decodeCoverage(value: unknown): { total_spus: number | null; missing_cost_spus: number | null } {
  const row = object(value);
  return {
    total_spus: row.total_spus === null || row.total_spus === undefined ? null : count(row.total_spus),
    missing_cost_spus: row.missing_cost_spus === null || row.missing_cost_spus === undefined ? null : count(row.missing_cost_spus),
  };
}

export interface SyncJob {
  job_name: string;
  severity: string;
  last_status: string | null;
}

export function decodeSyncStatus(value: unknown): { jobs: SyncJob[] } {
  const row = object(value);
  return {
    jobs: array(row.jobs, (entry) => {
      const job = object(entry);
      return { job_name: text(job.job_name), severity: text(job.severity), last_status: nullableText(job.last_status) };
    }),
  };
}

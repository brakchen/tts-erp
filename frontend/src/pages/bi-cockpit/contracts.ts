import { decodeShopAlias } from '../../shared/shop-name';
import { REPORTING_TIME_ZONE } from '../../shared/reporting-time';
import { decodeForecastQuality, type ForecastQuality } from '../../shared/forecast-quality';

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
  forecast_profit: DecimalText;
  forecast_quality?: ForecastQuality;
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
  sources?: unknown;
  forecast_quality?: ForecastQuality;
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
    forecast_profit: decimalText(row.forecast_profit),
    forecast_quality: decodeForecastQuality(row.forecast_quality),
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
    sources: row.sources, forecast_quality: decodeForecastQuality(row.forecast_quality),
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

export interface ForecastRun {
  runId: string;
  modelVersion: string;
  strategy: string;
  valuationBasis: 'as_of' | 'restated';
  isOfficial: boolean;
  isIntraday?: boolean;
  cutoffExclusive: string;
  costAsOf: string;
  createdAt: string;
}

function decodeRun(value: unknown): ForecastRun {
  const run = object(value);
  if (run.valuationBasis !== 'as_of' && run.valuationBasis !== 'restated') invalid();
  if (typeof run.isOfficial !== 'boolean' || (run.isOfficial && run.valuationBasis !== 'as_of')) invalid();
  return {
    runId: text(run.runId), modelVersion: text(run.modelVersion), strategy: text(run.strategy),
    isIntraday: run.isIntraday === true, valuationBasis: run.valuationBasis, isOfficial: run.isOfficial, cutoffExclusive: text(run.cutoffExclusive),
    costAsOf: text(run.costAsOf), createdAt: text(run.createdAt),
  };
}

// 本接口的金额、概率均为十进制字符串。禁止把缺失字段、空分母或待确认金额转成零。
function forecastDecimal(value: unknown): string {
  return typeof value === 'string' && /^-?\d+(\.\d+)?$/.test(value) ? value : invalid();
}
function forecastSample(value: unknown): DecimalText {
  return value === null ? null : forecastDecimal(value);
}
function forecastRate(value: unknown): DecimalText {
  const sample = forecastSample(value);
  return sample === null || (Number(sample) >= 0 && Number(sample) <= 1) ? sample : invalid();
}

function decodeForecastMetrics(value: unknown) {
  const m = object(value);
  const outstandingOrderCount = count(m.outstandingOrderCount);
  const confirmedOrderCount = count(m.confirmedOrderCount);
  const pendingOrderCount = count(m.pendingOrderCount);
  const provisionalOrderCount = count(m.provisionalOrderCount);
  const missingObservationCount = count(m.missingObservationCount);
  if (confirmedOrderCount + pendingOrderCount + provisionalOrderCount + missingObservationCount !== outstandingOrderCount) invalid();
  // 部分确认只能核对 matched* 同一批订单，整批实际与偏差必须留空。
  const fullSample = (entry: unknown) =>
    confirmedOrderCount < outstandingOrderCount && entry !== null ? invalid() : forecastSample(entry);
  return {
    outstandingOrderCount, confirmedOrderCount, pendingOrderCount, provisionalOrderCount, missingObservationCount,
    unbilledOrderCount: count(m.unbilledOrderCount),
    processingOrderCount: count(m.processingOrderCount),
    signedOutstandingOrderCount: count(m.signedOutstandingOrderCount),
    signedUnbilledOrderCount: count(m.signedUnbilledOrderCount),
    signedProcessingOrderCount: count(m.signedProcessingOrderCount),
    signedApplicationRiskOrderCount: count(m.signedApplicationRiskOrderCount),
    ageOver21OrderCount: count(m.ageOver21OrderCount),
    fallbackCostLineCount: count(m.fallbackCostLineCount),
    expectedContributionCny: forecastDecimal(m.expectedContributionCny),
    stressContributionCny: forecastDecimal(m.stressContributionCny),
    unbilledContributionCny: forecastDecimal(m.unbilledContributionCny),
    processingContributionCny: forecastDecimal(m.processingContributionCny),
    expectedFullLossOrderCount: forecastDecimal(m.expectedFullLossOrderCount),
    signedOutstandingContributionCny: forecastDecimal(m.signedOutstandingContributionCny),
    signedUnbilledContributionCny: forecastDecimal(m.signedUnbilledContributionCny),
    signedProcessingContributionCny: forecastDecimal(m.signedProcessingContributionCny),
    confirmationRate: forecastRate(m.confirmationRate),
    unbilledFullLossRate: forecastRate(m.unbilledFullLossRate),
    signedUnbilledFullLossRate: forecastRate(m.signedUnbilledFullLossRate),
    v14ContributionCny: forecastSample(m.v14ContributionCny),
    actualContributionCny: fullSample(m.actualContributionCny),
    expectedMinusActualCny: fullSample(m.expectedMinusActualCny),
    stressMinusActualCny: fullSample(m.stressMinusActualCny),
    v14MinusActualCny: fullSample(m.v14MinusActualCny),
    matchedExpectedCny: forecastSample(m.matchedExpectedCny),
    matchedActualCny: forecastSample(m.matchedActualCny),
    matchedExpectedMinusActualCny: forecastSample(m.matchedExpectedMinusActualCny),
    matchedStressMinusActualCny: forecastSample(m.matchedStressMinusActualCny),
    matchedV14MinusActualCny: forecastSample(m.matchedV14MinusActualCny),
  };
}

export type ForecastMetrics = ReturnType<typeof decodeForecastMetrics>;

export function decodeOutstandingProfit(value: unknown) {
  const data = object(value);
  if (data.timeZone !== REPORTING_TIME_ZONE || data.currency !== 'CNY') invalid();
  const run = data.run === null ? null : decodeRun(data.run);
  const totals = data.totals === null ? null : decodeForecastMetrics(data.totals);
  const rows = array(data.rows, entry => {
    const row = object(entry);
    return { shopPk: identity(row.shopPk), shopName: text(row.shopName), ...decodeForecastMetrics(row) };
  });
  if ((run === null) !== (totals === null) || (run === null && rows.length > 0)) invalid();
  return {
    asOfDate: text(data.asOfDate), knownAt: text(data.knownAt), run, totals, rows, runs: array(data.runs, decodeRun),
  };
}

export type OutstandingProfitSnapshot = ReturnType<typeof decodeOutstandingProfit>;


export function decodeBusiness(value: unknown) {
  const row = object(value);
  const comparison = object(row.comparison) as unknown as import('./comparison').Comparison;
  if (!Array.isArray(comparison.rows) || typeof row.empty !== 'boolean') return invalid();
  for (const item of comparison.rows) {
    object(item.current);
    decodeForecastQuality(item.forecast_quality);
  }
  return {
    comparison, empty: row.empty, sources: row.sources, historyAt: nullableText(row.history_at),
    forecast_quality: decodeForecastQuality(row.forecast_quality), range: decodeRange(row.range),
    series: array(row.series, item => decodeSeriesPoint({
      roi_real: null, roi_breakeven: null, ad_system_actual_roi: null, ad_system_breakeven_roi: null,
      ...object(item),
    })),
  };
}

export function decodeRoi(value: unknown) {
  const row = object(value);
  return {
    range: decodeRange(row.range), calculatedAt: nullableText(row.calculated_at),
    series: array(row.series, item => decodeSeriesPoint({ order_count: 0, ...object(item) })),
  };
}

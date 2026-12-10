export const metrics = {
  gmv: 'GMV', orders: '单量', adRoi: '广告 ROI', breakeven: '广告保本 ROI',
  ads: '广告成本', procurement: '采购成本', cost: '总成本', profit: '净利', forecast: '预测净利',
} as const;
export const presets = { today: '今天', yesterday: '昨天', week: '最近 7 日', month: '最近一个月', all: '全部时间' };
export type Metric = keyof typeof metrics;
export type Values = Record<Metric, string | null>;
export type Period = keyof typeof presets;
export type Point = { date: string; values: Values };
export interface ComparisonRow {
  shopPk: number | null;
  name: string;
  current: Values;
  previous: Values | null;
  defaultPriceLines: number;
  previousDefaultPriceLines: number | null;
  missingSales: number;
  previousMissingSales: number | null;
  unlinkedLines: number;
  previousUnlinkedLines: number | null;
  missingLossQuantities: number;
  previousMissingLossQuantities: number | null;
  days: Point[];
  previousDays: Point[];
}
export interface Comparison {
  rows: ComparisonRow[];
  rangeLabel: string;
  defaultPurchaseUnitCost: string;
}

export function valueOf(value: string | null | undefined) {
  if (value == null || !value.trim()) return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}
export function displayDifference(row: ComparisonRow, metric: Metric) {
  const a = valueOf(row.current[metric]), b = valueOf(row.previous?.[metric]);
  return a === null || b === null ? null : a - b;
}
export function formatValue(n: number | null, metric: Metric, signed = false) {
  if (n === null) return '—';
  return n.toLocaleString('zh-CN', {
    maximumFractionDigits: metric === 'orders' ? 0 : 2,
    minimumFractionDigits: metric === 'adRoi' || metric === 'breakeven' ? 2 : 0,
    signDisplay: signed ? 'exceptZero' : 'auto',
  });
}

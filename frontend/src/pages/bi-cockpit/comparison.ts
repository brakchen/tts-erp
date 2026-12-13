import { coverageHint, type ForecastQuality } from '../../shared/forecast-quality';

export const forecastProfitNote = `按订单创建日统计，预测净利 = 已结算实际利润 + 未结算订单的昨日 V15 客观预测 + 补估利润 − 当日广告费。${coverageHint}`;

export const metrics = {
  gmv: 'GMV', orders: '单量', adRoi: '广告 ROI', breakeven: '广告保本 ROI',
  ads: '广告成本', procurement: '采购成本', cost: '总成本', profit: '净利', forecast: '预测净利',
} as const;
export const presets = { yesterday: '昨天', week: '最近 7 日', month: '最近一个月', all: '全部时间' };
export type Metric = keyof typeof metrics;
export type Values = Record<Metric, string | null>;
export type Period = keyof typeof presets;

// 与后端 ComparisonWindow.for_shop 同一套口径：数据 T+1，所有预设档都截至昨天。
const presetDays: Record<Exclude<Period, 'all'>, number> = { yesterday: 1, week: 7, month: 30 };

function isoDay(day: Date): string {
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${day.getFullYear()}-${pad(day.getMonth() + 1)}-${pad(day.getDate())}`;
}

/** 预设周期换算成越南日历（UTC+7）下的绝对区间；「全部时间」返回 null（不传日期）。 */
export function presetToRange(period: Period, now = new Date()): { start: string; end: string } | null {
  if (period === 'all') return null;
  const vietnamNow = new Date(now.getTime() + (7 * 60 + now.getTimezoneOffset()) * 60_000);
  const end = new Date(vietnamNow.getFullYear(), vietnamNow.getMonth(), vietnamNow.getDate());
  end.setDate(end.getDate() - 1);
  const start = new Date(end);
  start.setDate(start.getDate() - (presetDays[period] - 1));
  return { start: isoDay(start), end: isoDay(end) };
}
export type Point = { date: string; values: Values; forecast_quality?: ForecastQuality };
export interface ComparisonRow {
  shopPk: number | null;
  name: string;
  current: Values;
  forecast_quality?: ForecastQuality;
  defaultPriceLines: number;
  missingSales: number;
  unlinkedLines: number;
  missingLossQuantities: number;
  days: Point[];
}
export interface Comparison {
  rows: ComparisonRow[];
  defaultPurchaseUnitCost: string;
}

export function valueOf(value: string | null | undefined) {
  if (value == null || !value.trim()) return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}
export function formatValue(n: number | null, metric: Metric) {
  if (n === null) return '—';
  return n.toLocaleString('zh-CN', {
    maximumFractionDigits: metric === 'orders' ? 0 : 2,
    minimumFractionDigits: metric === 'adRoi' || metric === 'breakeven' ? 2 : 0,
  });
}

import { coverageHint, type ForecastQuality } from '../../shared/forecast-quality';
import { reportingDate, shiftDay } from '../../shared/reporting-time';

export const forecastProfitNote = `按订单创建日统计。预测净利 = 已结算实际利润 + 未结算订单预测利润 + 补估利润 − 广告费。\n优先采用 V15 盘中预测，暂无时使用昨日收盘预测。昨日正式批次未就绪时，暂用昨日最后一次盘中预测。\n${coverageHint}`;

export const metrics = {
  gmv: 'GMV', orders: '单量', adRoi: '广告 ROI', breakeven: '广告保本 ROI',
  ads: '广告成本', procurement: '采购成本', cost: '总成本', profit: '净利', forecast: '预测净利',
} as const;
export const presets = { today: '今天', yesterday: '昨天', week: '最近 7 日', month: '最近一个月', all: '全部时间' };
export type Metric = keyof typeof metrics;
export type Values = Record<Metric, string | null>;
export type Period = keyof typeof presets;

// 今天和滚动窗口均含越南当天，昨天保留为独立完整日。
const presetDays: Record<Exclude<Period, 'today' | 'all'>, number> = { yesterday: 1, week: 7, month: 30 };

/** 预设周期换算成越南日历（UTC+7）下的绝对区间；「全部时间」返回 null（不传日期）。 */
export function presetToRange(period: Period, now = new Date()): { start: string; end: string } | null {
  if (period === 'all') return null;
  const today = reportingDate(now);
  if (period === 'today') return { start: today, end: today };
  const end = period === 'yesterday' ? shiftDay(today, -1) : today;
  return { start: shiftDay(end, 1 - presetDays[period]), end };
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

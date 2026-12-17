import type { EChartsOption } from 'echarts';
import * as echarts from 'echarts/core';
import type { DataZoomComponentOption } from 'echarts/components';
import { chartColors } from '../../shared/chart-theme';
import { amount } from './api';
import type * as F from './contracts';

/**
 * 每日趋势的两条序列。名字带日期口径（出账日 / 付款日），图例、tooltip 和等价
 * 数据表共用这一份定义；颜色沿用财务页原有图例色，不跟驾驶舱的系列配色走。
 */
export const TREND_SERIES = [
  { key: 'billedAmount', count: 'billCount', label: '账单结算额', date: '出账日', color: '#92d5c5' },
  { key: 'paidAmount', count: 'paidCount', label: '平台已打款', date: '付款日', color: '#028477' },
] as const;

export type TrendSeries = (typeof TREND_SERIES)[number];
export type TrendKey = TrendSeries['key'];

export const trendName = (item: TrendSeries) => `${item.label}（${item.date}）`;

/** 有记录但金额拿不到时的占位文案；金额本身仍是 null，不参与任何比较。 */
export const AMOUNT_UNAVAILABLE = '金额暂不可用';

export function trendDisplay(row: F.Trend, item: TrendSeries): string {
  const value = row.totals[item.key];
  return value === null && row.totals[item.count] > 0 ? AMOUNT_UNAVAILABLE : amount(value);
}

const compact = new Intl.NumberFormat('zh-CN', { notation: 'compact', maximumFractionDigits: 1 });

/** 展示用：坐标轴刻度只做数字缩写，权威金额字符串由 amount() 给出。 */
export function axisMoney(value: number): string {
  return Number.isFinite(value) ? '¥' + compact.format(value) : '—';
}

/** 超过这个天数才启用缩放：短区间所有柱子都在图内，滚轮缩放只会抢走页面滚动。 */
export const ZOOM_DAYS = 31;

/**
 * ECharts 6 不会为 dataZoom 滑块收缩 grid（推导见 bi-cockpit/chart-zoom.ts）：底部
 * 滑块占 52px，日期刻度必须结束在它上面。不缩放时不需要这段留白。
 */
export const TREND_GRID = { left: 8, right: 8, top: 44, bottom: 8, containLabel: true };
export const TREND_GRID_ZOOM = { ...TREND_GRID, bottom: 58 };

/**
 * 条目始终存在、只切换开关：setOption 默认合并，删掉条目不会移除已有组件。
 * inside 用 disabled 关闭；slider 不读 disabled（ECharts 6.1.0 的 SliderZoomView
 * 只看 show），必须切 show 才会真正隐藏。
 */
export function buildTrendZoom(dayCount: number): DataZoomComponentOption[] {
  const zoomed = dayCount > ZOOM_DAYS;
  return [
    { type: 'inside', xAxisIndex: 0, disabled: !zoomed },
    { type: 'slider', xAxisIndex: 0, disabled: !zoomed, show: zoomed },
  ];
}

function barPoint(row: F.Trend, item: TrendSeries, muted: string) {
  const value = row.totals[item.key];
  if (value === null) {
    // 有记录但金额不可用：画一条灰色基线短柱，数值仍是 0，不伪造高度。
    return row.totals[item.count] > 0 ? { value: 0, itemStyle: { color: muted } } : null;
  }
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

/** Pure option builder: ECharts owns drawing, legend toggling and tooltips. */
export function buildTrendOption(rows: F.Trend[], all: boolean): EChartsOption {
  const colors = chartColors();
  const byDay = new Map(rows.map((row) => [row.day, row] as const));
  const points = TREND_SERIES.map((item) => rows.map((row) => barPoint(row, item, colors.muted)));
  const plotted = points.flatMap((series) =>
    series.flatMap((point) => (point === null ? [] : typeof point === 'number' ? [point] : [point.value])),
  );
  const lowest = plotted.reduce((low, value) => Math.min(low, value), 0);
  // 全是 0 或负数时零线落在纵轴顶端，barMinHeight 撑起来的柱子会被裁掉：给零线上方留一点空间。
  const headroom = plotted.some((value) => value > 0) ? undefined : Math.max(1, -lowest * 0.1);
  return {
    animation: false,
    color: TREND_SERIES.map((item) => item.color),
    grid: rows.length > ZOOM_DAYS ? { ...TREND_GRID_ZOOM } : { ...TREND_GRID },
    legend: {
      top: 0,
      left: 0,
      icon: 'roundRect',
      itemWidth: 10,
      itemHeight: 10,
      textStyle: { color: colors.muted },
      data: TREND_SERIES.map(trendName),
      selectedMode: true,
    },
    tooltip: {
      trigger: 'axis',
      confine: true,
      formatter: (params) => {
        const items = Array.isArray(params) ? params : [params];
        const day = String(items[0]?.name ?? '');
        const row = byDay.get(day);
        if (!row) return echarts.format.encodeHTML(day);
        const lines = TREND_SERIES.map(
          (item) =>
            `<span style="display:inline-block;width:10px;height:10px;margin-right:6px;border-radius:2px;background:${item.color}"></span>` +
            `${echarts.format.encodeHTML(trendName(item))}: <strong>${echarts.format.encodeHTML(trendDisplay(row, item))}</strong>`,
        );
        return [echarts.format.encodeHTML(day), ...lines].join('<br/>');
      },
    },
    xAxis: {
      type: 'category',
      data: rows.map((row) => row.day),
      axisLabel: {
        color: colors.muted,
        hideOverlap: true,
        formatter: (value) => String(value).slice(all ? 2 : 5),
      },
      axisLine: { lineStyle: { color: colors.rule } },
      axisTick: { show: false },
    },
    yAxis: {
      type: 'value',
      ...(headroom === undefined ? {} : { max: headroom }),
      axisLabel: { color: colors.muted, formatter: (value) => axisMoney(Number(value)) },
      splitLine: { lineStyle: { color: colors.rule } },
    },
    dataZoom: buildTrendZoom(rows.length),
    series: TREND_SERIES.map((item, index) => ({
      name: trendName(item),
      type: 'bar',
      barGap: '10%',
      barCategoryGap: '30%',
      barMinHeight: 4,
      itemStyle: { color: item.color, borderRadius: 3 },
      emphasis: { focus: 'series' },
      data: points[index],
    })),
  };
}

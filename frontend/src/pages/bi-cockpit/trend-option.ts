import type { EChartsOption } from 'echarts';
import * as echarts from 'echarts/core';
import { displayForecastQuality } from '../../shared/forecast-quality';
import type { CockpitSeriesPoint } from './contracts';
import { buildZoomOptions, CHART_GRID } from './chart-zoom';
import { chartColors, chartSeriesColors } from '../../shared/chart-theme';
import { formatCompact, formatInteger, formatMoney, toNumber } from './format';

// paletteIndex 绑定 chartSeriesColors() 的固定下标,系列重排时颜色不跟着漂移
// (卡片文案写死了「玫红色虚线为预测净利」,预测净利必须保持玫红)。
const SERIES = [
  { key: 'gmv', label: 'GMV', axis: 0, money: true, paletteIndex: 0 },
  { key: 'net_profit', label: '净利', axis: 0, money: true, paletteIndex: 1 },
  { key: 'forecast_profit', label: '预测净利', axis: 0, money: true, paletteIndex: 4 },
  { key: 'ad_spend', label: '广告花费', axis: 0, money: true, paletteIndex: 2 },
  { key: 'order_count', label: '订单数', axis: 1, money: false, paletteIndex: 3 },
] as const;

/** Pure option builder: ECharts owns drawing, legend toggling and tooltips. */
export function buildTrendOption(rows: CockpitSeriesPoint[]): EChartsOption {
  const colors = chartColors();
  const palette = chartSeriesColors();
  return {
    animation: false,
    color: palette,
    grid: { ...CHART_GRID },
    legend: {
      top: 0,
      left: 0,
      icon: 'roundRect',
      itemWidth: 12,
      itemHeight: 4,
      textStyle: { color: colors.muted },
      data: SERIES.map((series) => series.label),
      selectedMode: true,
    },
    tooltip: {
      trigger: 'axis',
      confine: true,
      formatter: (params) => {
        const items = Array.isArray(params) ? params : [params];
        const title = items[0]?.name ?? '';
        const lines = items.map((item) => {
          const meta = SERIES.find((series) => series.label === item.seriesName);
          const value = item.value === null || item.value === undefined ? null : String(item.value);
          const text = meta?.money ? formatMoney(value) : formatInteger(Number(value));
          const line = `${item.marker}${echarts.format.encodeHTML(String(item.seriesName))}: ${text}`;
          const quality = meta?.key === 'forecast_profit'
            ? displayForecastQuality(rows[item.dataIndex]?.forecast_quality) : undefined;
          if (!quality) return line;
          return [line, ...[quality.detail, quality.estimated, quality.missing]
            .filter(Boolean).map(value => echarts.format.encodeHTML(value))].join('<br/>');
        });
        return [echarts.format.encodeHTML(String(title)), ...lines].join('<br/>');
      },
    },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: rows.map((row) => row.date.slice(5)),
      axisLabel: { color: colors.muted, hideOverlap: true },
      axisLine: { lineStyle: { color: colors.rule } },
      axisTick: { show: false },
    },
    yAxis: [
      {
        type: 'value',
        axisLabel: { color: colors.muted, formatter: (value) => formatCompact(String(value)) },
        splitLine: { lineStyle: { color: colors.rule } },
      },
      {
        type: 'value',
        minInterval: 1,
        axisLabel: { color: colors.muted, formatter: (value) => formatInteger(Number(value)) },
        splitLine: { show: false },
      },
    ],
    dataZoom: buildZoomOptions(),
    series: SERIES.map((series) => ({
      name: series.label,
      type: 'line',
      yAxisIndex: series.axis,
      smooth: false,
      connectNulls: false,
      showSymbol: rows.length === 1 || series.key === 'forecast_profit',
      showAllSymbol: series.key === 'forecast_profit',
      symbol: series.key === 'forecast_profit' ? 'diamond' : 'emptyCircle',
      symbolSize: rows.length === 1 ? 8 : 6,
      emphasis: { focus: 'series' },
      itemStyle: { color: palette[series.paletteIndex] },
      lineStyle: { width: 2, type: series.key === 'forecast_profit' ? 'dashed' : 'solid', color: palette[series.paletteIndex] },
      data: rows.map(row => {
        if (series.key === 'order_count') return row.order_count;
        const value = toNumber(row[series.key]);
        return series.key === 'forecast_profit' && value !== null && row.forecast_quality?.missing_count
          ? { value, symbol: 'emptyDiamond', symbolSize: 9 } : value;
      }),
    })),
  };
}

import type { EChartsOption } from 'echarts';
import * as echarts from 'echarts/core';
import type { CockpitSeriesPoint } from './contracts';
import { buildZoomOptions } from './chart-zoom';
import { chartColors } from './chart-theme';
import { formatRoi, toNumber } from './format';

const ROI_SERIES = [
  { key: 'roi_real', label: '实际 ROI' },
  { key: 'roi_breakeven', label: '实际保本 ROI' },
  { key: 'ad_system_actual_roi', label: '广告系统实际 ROI' },
  { key: 'ad_system_breakeven_roi', label: '广告系统保本 ROI ≈' },
] as const;

/** Pure option builder: the four ROI ratios are unit-less, so they share one axis. */
export function buildRoiOption(rows: CockpitSeriesPoint[]): EChartsOption {
  const colors = chartColors();
  return {
    animation: false,
    color: [colors.accent, '#8b5cf6', '#f59e0b', '#10b981'],
    grid: { left: 8, right: 8, top: 44, bottom: 8, containLabel: true },
    legend: {
      top: 0,
      left: 0,
      icon: 'roundRect',
      itemWidth: 12,
      itemHeight: 4,
      textStyle: { color: colors.muted },
      data: ROI_SERIES.map((series) => series.label),
      selectedMode: true,
    },
    tooltip: {
      trigger: 'axis',
      formatter: (params) => {
        const items = Array.isArray(params) ? params : [params];
        const title = items[0]?.name ?? '';
        const lines = items.map((item) => {
          const value = item.value === null || item.value === undefined ? null : Number(item.value);
          const text = value === null || !Number.isFinite(value) ? '—' : value.toFixed(4);
          return `${item.marker}${echarts.format.encodeHTML(String(item.seriesName))}: ${text}`;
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
    yAxis: {
      type: 'value',
      axisLabel: { color: colors.muted, formatter: (value) => formatRoi(String(value)) },
      splitLine: { lineStyle: { color: colors.rule } },
    },
    dataZoom: buildZoomOptions(),
    series: ROI_SERIES.map((series) => ({
      name: series.label,
      type: 'line',
      yAxisIndex: 0,
      smooth: false,
      showSymbol: false,
      emphasis: { focus: 'series' },
      lineStyle: { width: 2 },
      data: rows.map((row) => toNumber(row[series.key])),
    })),
  };
}

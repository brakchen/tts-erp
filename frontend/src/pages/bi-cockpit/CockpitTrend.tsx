import { useMemo } from 'react';
import type { EChartsOption } from 'echarts';
import ReactEChartsCore from 'echarts-for-react/lib/core';
import * as echarts from 'echarts/core';
import { LineChart } from 'echarts/charts';
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import type { CockpitSeriesPoint } from './contracts';
import { chartColors } from './chart-theme';
import { formatCompact, formatInteger, formatMoney, toNumber } from './format';

echarts.use([LineChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer]);

const SERIES = [
  { key: 'gmv', label: 'GMV', axis: 0, money: true },
  { key: 'net_profit', label: '净利', axis: 0, money: true },
  { key: 'ad_spend', label: '广告花费', axis: 0, money: true },
  { key: 'order_count', label: '订单数', axis: 1, money: false },
] as const;

/** Presentation adapter only: ECharts owns drawing, legend toggling and tooltips. */
export default function CockpitTrend({ rows }: { rows: CockpitSeriesPoint[] }) {
  const option = useMemo<EChartsOption>(() => {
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
        data: SERIES.map((series) => series.label),
        selectedMode: true,
      },
      tooltip: {
        trigger: 'axis',
        formatter: (params) => {
          const items = Array.isArray(params) ? params : [params];
          const title = items[0]?.name ?? '';
          const lines = items.map((item) => {
            const meta = SERIES.find((series) => series.label === item.seriesName);
            const value = item.value === null || item.value === undefined ? null : String(item.value);
            const text = meta?.money ? formatMoney(value) : formatInteger(Number(value));
            return `${item.marker}${echarts.format.encodeHTML(String(item.seriesName))}: ${text}`;
          });
          return [echarts.format.encodeHTML(String(title)), ...lines].join('<br/>');
        },
      },
      xAxis: {
        type: 'category',
        boundaryGap: false,
        data: rows.map((row) => row.date.slice(5)),
        axisLabel: { color: colors.muted },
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
      series: SERIES.map((series) => ({
        name: series.label,
        type: 'line',
        yAxisIndex: series.axis,
        smooth: false,
        showSymbol: false,
        emphasis: { focus: 'series' },
        lineStyle: { width: 2 },
        data: rows.map((row) => (series.key === 'order_count'
          ? row.order_count
          : toNumber(series.key === 'gmv' ? row.gmv : series.key === 'net_profit' ? row.net_profit : row.ad_spend))),
      })),
    };
  }, [rows]);

  return <div className="min-w-0 w-full" role="img" aria-label={`GMV、广告花费与订单数每日趋势，共 ${rows.length} 天`}>
    <ReactEChartsCore echarts={echarts} option={option} opts={{ renderer: 'canvas' }} style={{ height: 300, width: '100%' }} />
  </div>;
}

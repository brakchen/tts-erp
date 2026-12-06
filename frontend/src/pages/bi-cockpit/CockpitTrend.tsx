import { useMemo } from 'react';
import type { EChartsOption } from 'echarts';
import ReactEChartsCore from 'echarts-for-react/lib/core';
import * as echarts from 'echarts/core';
import { LineChart } from 'echarts/charts';
import { GridComponent, TooltipComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import type { CockpitSeriesPoint } from './contracts';
import { chartColors } from './chart-theme';
import { formatCompact, formatInteger, formatMoney, toNumber } from './format';

echarts.use([LineChart, GridComponent, TooltipComponent, CanvasRenderer]);

export type TrendMetric = 'gmv' | 'order_count' | 'ad_spend';

const METRIC_META: Record<TrendMetric, { label: string; money: boolean }> = {
  gmv: { label: 'GMV', money: true },
  order_count: { label: '订单数', money: false },
  ad_spend: { label: '广告花费', money: true },
};

/** Presentation adapter only: ECharts owns drawing, scaling and tooltips. */
export default function CockpitTrend({ rows, metric }: { rows: CockpitSeriesPoint[]; metric: TrendMetric }) {
  const option = useMemo<EChartsOption>(() => {
    const meta = METRIC_META[metric];
    const colors = chartColors();
    return {
      animation: false,
      color: [colors.accent],
      grid: { left: 8, right: 20, top: 16, bottom: 8, containLabel: true },
      tooltip: {
        trigger: 'axis',
        valueFormatter: (value) => (meta.money ? formatMoney(String(value)) : formatInteger(Number(value))),
      },
      xAxis: {
        type: 'category',
        boundaryGap: false,
        data: rows.map((row) => row.date.slice(5)),
        axisLabel: { color: colors.muted },
        axisLine: { lineStyle: { color: colors.rule } },
        axisTick: { show: false },
      },
      yAxis: {
        type: 'value',
        axisLabel: { color: colors.muted, formatter: (value) => (meta.money ? formatCompact(String(value)) : formatInteger(Number(value))) },
        splitLine: { lineStyle: { color: colors.rule } },
      },
      series: [
        {
          name: meta.label,
          type: 'line',
          smooth: false,
          showSymbol: false,
          data: rows.map((row) => (metric === 'order_count' ? row.order_count : toNumber(metric === 'gmv' ? row.gmv : row.ad_spend))),
          lineStyle: { width: 2 },
          areaStyle: { opacity: 0.08 },
        },
      ],
    };
  }, [rows, metric]);

  return <div className="min-w-0 w-full" role="img" aria-label={`${METRIC_META[metric].label}趋势，共 ${rows.length} 天`}>
    <ReactEChartsCore echarts={echarts} option={option} notMerge opts={{ renderer: 'canvas' }} style={{ height: 280, width: '100%' }} />
  </div>;
}

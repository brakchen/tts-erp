import { useId, useMemo } from 'react';
import SeriesDataTable from './SeriesDataTable';
import ReactEChartsCore from 'echarts-for-react/lib/core';
import * as echarts from 'echarts/core';
import { LineChart } from 'echarts/charts';
import { DataZoomComponent, GridComponent, LegendComponent, TooltipComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import type { CockpitSeriesPoint } from './contracts';
import { buildTrendOption } from './trend-option';

echarts.use([LineChart, GridComponent, LegendComponent, TooltipComponent, DataZoomComponent, CanvasRenderer]);

/** Presentation adapter only: ECharts owns drawing, legend toggling and tooltips. */
export default function CockpitTrend({ rows }: { rows: CockpitSeriesPoint[] }) {
  const option = useMemo(() => buildTrendOption(rows), [rows]);
  const tableId = useId();
  if (rows.length === 0) {
    return <p className="text-sm text-muted">当前范围暂无每日数据</p>;
  }
  return <>
    <div className="min-w-0 w-full overflow-hidden" role="img" aria-label={`GMV、净利、预测净利、广告花费与订单数每日趋势，共 ${rows.length} 天。滚轮或拖动滑块可缩放日期与金额范围`} aria-details={tableId}>
      <ReactEChartsCore echarts={echarts} option={option} opts={{ renderer: 'canvas' }} style={{ height: 300, width: '100%' }} />
    </div>
    <SeriesDataTable id={tableId} kind="trend" rows={rows} />
  </>;
}

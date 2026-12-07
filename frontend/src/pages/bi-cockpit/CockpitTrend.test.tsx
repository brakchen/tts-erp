import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import CockpitTrend from './CockpitTrend';
import { buildTrendOption } from './trend-option';
import { CHART_GRID } from './chart-zoom';
import { chartSeriesColors } from './chart-theme';

const probe = vi.hoisted(() => ({ option: undefined as Record<string, unknown> | undefined }));
vi.mock('echarts-for-react/lib/core', () => ({
  default: (props: { option: Record<string, unknown> }) => {
    probe.option = props.option;
    return null;
  },
}));
vi.mock('echarts/core', () => ({ use: vi.fn(), format: { encodeHTML: (value: string) => value } }));
vi.mock('echarts/charts', () => ({ LineChart: {} }));
vi.mock('echarts/components', () => ({ DataZoomComponent: {}, GridComponent: {}, LegendComponent: {}, TooltipComponent: {} }));
vi.mock('echarts/renderers', () => ({ CanvasRenderer: {} }));

const rows = [
  { date: '2026-11-01', gmv: '100.0000', order_count: 1, ad_spend: '8.0000', net_profit: '30.0000', roi_real: '3.7500', roi_breakeven: '4.2000', ad_system_actual_roi: '2.1000', ad_system_breakeven_roi: null },
  { date: '2026-11-02', gmv: '200.0000', order_count: 2, ad_spend: '9.0000', net_profit: '-5.0000', roi_real: null, roi_breakeven: null, ad_system_actual_roi: null, ad_system_breakeven_roi: null },
];

type TrendOptionShape = {
  color: string[];
  grid: { left: number; right: number; top: number; bottom: number; containLabel: boolean };
  xAxis: { data: string[]; axisLabel: { hideOverlap?: boolean } };
  legend: { data: string[]; selectedMode: boolean };
  series: { name: string; type: string; yAxisIndex: number; data: (number | null)[] }[];
  dataZoom: { type?: string; xAxisIndex?: number; yAxisIndex?: number; orient?: string; filterMode?: string }[];
};

afterEach(() => { probe.option = undefined; });

describe('cockpit trend chart', () => {
  it('overlays GMV, net profit, ad spend and order count as legend-toggleable series', () => {
    render(<CockpitTrend rows={rows} />);
    const option = probe.option as TrendOptionShape;
    expect(option.xAxis.data).toEqual(['11-01', '11-02']);
    expect(option.legend).toMatchObject({ data: ['GMV', '净利', '广告花费', '订单数'], selectedMode: true });
    expect(option.series).toHaveLength(4);
    expect(option.series[0]).toMatchObject({ name: 'GMV', type: 'line', yAxisIndex: 0, data: [100, 200] });
    expect(option.series[1]).toMatchObject({ name: '净利', type: 'line', yAxisIndex: 0, data: [30, -5] });
    expect(option.series[2]).toMatchObject({ name: '广告花费', type: 'line', yAxisIndex: 0, data: [8, 9] });
    expect(option.series[3]).toMatchObject({ name: '订单数', type: 'line', yAxisIndex: 1, data: [1, 2] });
  });

  it('zooms the date axis and the money axis while the order-count axis keeps its automatic scale', () => {
    const option = buildTrendOption(rows) as unknown as TrendOptionShape;
    expect(option.dataZoom).toHaveLength(4);
    expect(option.dataZoom[0]).toMatchObject({ type: 'inside', xAxisIndex: 0 });
    expect(option.dataZoom[1]).toMatchObject({ type: 'slider', xAxisIndex: 0 });
    expect(option.dataZoom[2]).toMatchObject({ type: 'inside', yAxisIndex: 0, filterMode: 'none' });
    expect(option.dataZoom[3]).toMatchObject({ type: 'slider', yAxisIndex: 0, orient: 'vertical', filterMode: 'none' });
    expect(option.dataZoom.some((zoom) => zoom.yAxisIndex === 1)).toBe(false);
  });

  it('reserves grid space for the zoom sliders instead of letting them cover the axis labels', () => {
    const option = buildTrendOption(rows) as unknown as TrendOptionShape;
    expect(option.grid).toEqual(CHART_GRID);
  });

  it('paints the series with the shared chart palette', () => {
    const option = buildTrendOption(rows) as unknown as TrendOptionShape;
    expect(option.color).toEqual(chartSeriesColors());
  });

  it('hides overlapping date labels when the range grows', () => {
    const option = buildTrendOption(rows) as unknown as TrendOptionShape;
    expect(option.xAxis.axisLabel.hideOverlap).toBe(true);
  });

  it('shows an empty state instead of an empty chart when there are no daily rows', () => {
    render(<CockpitTrend rows={[]} />);
    expect(screen.getByText('当前范围暂无每日数据')).toBeVisible();
    expect(probe.option).toBeUndefined();
  });
});

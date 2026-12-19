import { render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import CockpitRoiTrend from './CockpitRoiTrend';
import { buildRoiOption } from './roi-option';
import { buildTrendOption } from './trend-option';
import { CHART_GRID } from './chart-zoom';
import { chartSeriesColors } from '../../shared/chart-theme';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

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
  { date: '2026-11-01', gmv: '100.0000', order_count: 1, ad_spend: '8.0000', net_profit: '30.0000', forecast_profit: null, roi_real: '3.7500', roi_breakeven: '4.2000', ad_system_actual_roi: '2.1000', ad_system_breakeven_roi: '1.9500' },
  { date: '2026-11-02', gmv: '200.0000', order_count: 2, ad_spend: '9.0000', net_profit: '-5.0000', forecast_profit: null, roi_real: null, roi_breakeven: null, ad_system_actual_roi: null, ad_system_breakeven_roi: null },
];

type TooltipParam = { name?: string; seriesName?: string; value?: number | null; marker?: string };

type RoiOptionShape = {
  color: string[];
  grid: { left: number; right: number; top: number; bottom: number; containLabel: boolean };
  xAxis: { data: string[]; axisLabel: { hideOverlap?: boolean } };
  yAxis: { type?: string };
  legend: { data: string[]; selectedMode: boolean };
  tooltip: { formatter: (params: TooltipParam[]) => string };
  series: { name: string; type: string; yAxisIndex: number; data: (number | null)[] }[];
  dataZoom: { type?: string; xAxisIndex?: number; yAxisIndex?: number; orient?: string; filterMode?: string }[];
};

afterEach(() => { probe.option = undefined; });

describe('cockpit ROI trend chart', () => {
  it('plots the four ROI ratios as legend-toggleable series on one shared axis', () => {
    render(<CockpitRoiTrend rows={rows} />);
    const option = probe.option as RoiOptionShape;
    expect(option.xAxis.data).toEqual(['11-01', '11-02']);
    expect(option.legend).toMatchObject({ data: ['实际 ROI', '实际保本 ROI', '广告系统实际 ROI', '广告系统保本 ROI ≈'], selectedMode: true });
    expect(option.series).toHaveLength(4);
    expect(option.series[0]).toMatchObject({ name: '实际 ROI', type: 'line', yAxisIndex: 0, data: [3.75, null] });
    expect(option.series[1]).toMatchObject({ name: '实际保本 ROI', type: 'line', yAxisIndex: 0, data: [4.2, null] });
    expect(option.series[2]).toMatchObject({ name: '广告系统实际 ROI', type: 'line', yAxisIndex: 0, data: [2.1, null] });
    expect(option.series[3]).toMatchObject({ name: '广告系统保本 ROI ≈', type: 'line', yAxisIndex: 0, data: [1.95, null] });
    expect(Array.isArray(option.yAxis)).toBe(false);
    expect(option.yAxis.type).toBe('value');
    expect(option.series.every((series) => series.yAxisIndex === 0)).toBe(true);
    const alternative = screen.getByRole('grid', { name: '每日 ROI 数据' });
    expect(within(alternative).getByText('2026-11-01')).toBeInTheDocument();
    expect(within(alternative).getByText('3.75')).toBeInTheDocument();
    expect(within(alternative).getByText('1.95')).toBeInTheDocument();
    expect(screen.getByRole('img', { name: /ROI 趋势/ })).toHaveAttribute('aria-details', alternative.id);
  });

  it('shows single-day ROI points without adding markers to multi-day trends', () => {
    const single = buildRoiOption(rows.slice(0, 1)) as unknown as RoiOptionShape;
    const multi = buildRoiOption(rows) as unknown as RoiOptionShape;
    expect(single.series.map(series => series.data)).toEqual([[3.75], [4.2], [2.1], [1.95]]);
    for (const series of single.series) expect(series).toMatchObject({ showSymbol: true });
    for (const series of multi.series) expect(series).toMatchObject({ showSymbol: false });
  });

  it('shares the trend chart zoom configuration for the date axis and the ROI axis', () => {
    const roi = buildRoiOption(rows) as unknown as RoiOptionShape;
    const trend = buildTrendOption(rows) as unknown as RoiOptionShape;
    expect(roi.dataZoom).toEqual(trend.dataZoom);
    expect(roi.dataZoom).toHaveLength(4);
    expect(roi.dataZoom[0]).toMatchObject({ type: 'inside', xAxisIndex: 0 });
    expect(roi.dataZoom[1]).toMatchObject({ type: 'slider', xAxisIndex: 0 });
    expect(roi.dataZoom[2]).toMatchObject({ type: 'inside', yAxisIndex: 0, filterMode: 'none' });
    expect(roi.dataZoom[3]).toMatchObject({ type: 'slider', yAxisIndex: 0, orient: 'vertical', filterMode: 'none' });
  });

  it('shares the trend chart grid insets and series palette', () => {
    const roi = buildRoiOption(rows) as unknown as RoiOptionShape;
    const trend = buildTrendOption(rows) as unknown as RoiOptionShape;
    expect(roi.grid).toEqual(CHART_GRID);
    expect(roi.grid).toEqual(trend.grid);
    expect(roi.color).toEqual(chartSeriesColors());
    expect(roi.color).toEqual(trend.color);
  });

  it('marks the ad-system breakeven ROI as an estimate and shows four decimals in the tooltip', () => {
    const option = buildRoiOption(rows) as unknown as RoiOptionShape;
    expect(option.legend.data.filter((label) => label.includes('≈'))).toEqual(['广告系统保本 ROI ≈']);
    const html = option.tooltip.formatter([
      { name: '11-01', seriesName: '实际 ROI', value: 3.75, marker: '●' },
      { name: '11-01', seriesName: '广告系统保本 ROI ≈', value: 1.95, marker: '■' },
      { name: '11-01', seriesName: '实际保本 ROI', value: null, marker: '◆' },
    ]);
    expect(html).toContain('3.7500');
    expect(html).toContain('1.9500');
    expect(html).toContain('—');
  });

  it('shows an empty state instead of an empty chart when there are no daily rows', () => {
    render(<CockpitRoiTrend rows={[]} />);
    expect(screen.getByText('当前范围暂无每日数据')).toBeVisible();
    expect(probe.option).toBeUndefined();
  });

  it('virtualizes the equivalent ROI data table and unmounts rows outside the viewport', () => {
    const many = Array.from({ length: 40 }, (_, index) => ({
      ...rows[0], date: '2026-11-' + String(index + 1).padStart(2, '0'),
    }));
    render(<CockpitRoiTrend rows={many} />);
    const grid = screen.getByRole('grid', { name: '每日 ROI 数据' });
    expect(grid).toHaveAttribute('aria-rowcount', '41');
    const renderedRows = within(grid).getAllByRole('row');
    expect(renderedRows.length).toBeGreaterThan(1);
    expect(renderedRows.length).toBeLessThan(40);
    expect(within(grid).getByRole('rowheader', { name: '2026-11-01' })).toBeInTheDocument();
    expect(within(grid).queryByRole('rowheader', { name: '2026-11-40' })).toBeNull();
  });
});

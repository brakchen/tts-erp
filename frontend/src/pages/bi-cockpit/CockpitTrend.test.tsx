import { render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import CockpitTrend from './CockpitTrend';

const probe = vi.hoisted(() => ({ option: undefined as Record<string, unknown> | undefined }));
vi.mock('echarts-for-react/lib/core', () => ({
  default: (props: { option: Record<string, unknown> }) => {
    probe.option = props.option;
    return null;
  },
}));
vi.mock('echarts/core', () => ({ use: vi.fn() }));
vi.mock('echarts/charts', () => ({ LineChart: {} }));
vi.mock('echarts/components', () => ({ GridComponent: {}, TooltipComponent: {} }));
vi.mock('echarts/renderers', () => ({ CanvasRenderer: {} }));

const rows = [
  { date: '2026-11-01', gmv: '100.0000', order_count: 1, ad_spend: '8.0000' },
  { date: '2026-11-02', gmv: '200.0000', order_count: 2, ad_spend: '9.0000' },
];

afterEach(() => { probe.option = undefined; });

describe('cockpit trend chart', () => {
  it('feeds server values into an ECharts line series without client aggregation', () => {
    render(<CockpitTrend rows={rows} metric="gmv" />);
    const option = probe.option as {
      xAxis: { data: string[] };
      series: { name: string; type: string; data: (number | null)[] }[];
    };
    expect(option.xAxis.data).toEqual(['11-01', '11-02']);
    expect(option.series[0]).toMatchObject({ name: 'GMV', type: 'line', data: [100, 200] });
  });

  it('switches the metric series without changing the rows', () => {
    const view = render(<CockpitTrend rows={rows} metric="gmv" />);
    view.rerender(<CockpitTrend rows={rows} metric="order_count" />);
    const option = probe.option as { series: { name: string; data: (number | null)[] }[] };
    expect(option.series[0]).toMatchObject({ name: '订单数', data: [1, 2] });
  });
});

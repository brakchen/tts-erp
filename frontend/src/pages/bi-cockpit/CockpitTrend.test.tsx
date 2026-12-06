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
vi.mock('echarts/components', () => ({ GridComponent: {}, LegendComponent: {}, TooltipComponent: {} }));
vi.mock('echarts/renderers', () => ({ CanvasRenderer: {} }));

const rows = [
  { date: '2026-11-01', gmv: '100.0000', order_count: 1, ad_spend: '8.0000', net_profit: '30.0000' },
  { date: '2026-11-02', gmv: '200.0000', order_count: 2, ad_spend: '9.0000', net_profit: '-5.0000' },
];

afterEach(() => { probe.option = undefined; });

describe('cockpit trend chart', () => {
  it('overlays GMV, net profit, ad spend and order count as legend-toggleable series', () => {
    render(<CockpitTrend rows={rows} />);
    const option = probe.option as {
      xAxis: { data: string[] };
      legend: { data: string[]; selectedMode: boolean };
      series: { name: string; type: string; yAxisIndex: number; data: (number | null)[] }[];
    };
    expect(option.xAxis.data).toEqual(['11-01', '11-02']);
    expect(option.legend).toMatchObject({ data: ['GMV', '净利', '广告花费', '订单数'], selectedMode: true });
    expect(option.series).toHaveLength(4);
    expect(option.series[0]).toMatchObject({ name: 'GMV', type: 'line', yAxisIndex: 0, data: [100, 200] });
    expect(option.series[1]).toMatchObject({ name: '净利', type: 'line', yAxisIndex: 0, data: [30, -5] });
    expect(option.series[2]).toMatchObject({ name: '广告花费', type: 'line', yAxisIndex: 0, data: [8, 9] });
    expect(option.series[3]).toMatchObject({ name: '订单数', type: 'line', yAxisIndex: 1, data: [1, 2] });
  });
});

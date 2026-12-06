import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ShopComparison from './ShopComparison';

const probe = vi.hoisted(() => ({
  option: undefined as Record<string, unknown> | undefined,
  events: undefined as Record<string, (params: { dataIndex: number }) => void> | undefined,
}));
vi.mock('echarts-for-react/lib/core', () => ({
  default: (props: { option: Record<string, unknown>; onEvents: Record<string, (params: { dataIndex: number }) => void> }) => {
    probe.option = props.option;
    probe.events = props.onEvents;
    return null;
  },
}));
vi.mock('echarts/core', () => ({ use: vi.fn(), format: { encodeHTML: (value: string) => value } }));
vi.mock('echarts/charts', () => ({ BarChart: {} }));
vi.mock('echarts/components', () => ({ GridComponent: {}, TooltipComponent: {} }));
vi.mock('echarts/renderers', () => ({ CanvasRenderer: {} }));

const shops = [
  { shop_pk: 1, shop_id: 'A', account_name: '测试店铺A', shop_alias: null, region: 'VN', gmv: '1000.0000', order_count: 12, ad_spend: '80.0000' },
  { shop_pk: 2, shop_id: 'B', account_name: '测试店铺B', shop_alias: null, region: 'VN', gmv: '500.0000', order_count: 3, ad_spend: '10.0000' },
];

afterEach(() => { probe.option = undefined; probe.events = undefined; });

describe('shop comparison chart', () => {
  it('renders server GMV as horizontal bars and forwards clicks as shop selection', () => {
    const onSelect = vi.fn();
    render(<ShopComparison shops={shops} onSelect={onSelect} />);
    const option = probe.option as { yAxis: { data: string[] }; series: { data: number[] }[] };
    expect(option.yAxis.data).toEqual(['测试店铺A', '测试店铺B']);
    expect(option.series[0].data).toEqual([1000, 500]);
    probe.events!.click({ dataIndex: 1 });
    expect(onSelect).toHaveBeenCalledWith(2);
  });

  it('states the empty comparison instead of drawing an empty chart', () => {
    render(<ShopComparison shops={[]} onSelect={vi.fn()} />);
    expect(screen.getByText('当前范围暂无店铺经营数据')).toBeVisible();
  });
});

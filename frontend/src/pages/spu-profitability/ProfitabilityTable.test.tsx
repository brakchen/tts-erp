import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { ProfitabilityTable, sortLabel } from './ProfitabilityTable';
import type { ProfitRow } from './contracts';

const base: ProfitRow = { spu_pk: '1', spu_id: 'TEST_SPU', title: 'TEST 商品', status: 'ACTIVATE', main_image_url: null };
const props = {
  rows: [base], sort: 'net_profit', order: 'asc' as const, prices: false, meta: {}, selected: [],
  onSelect: vi.fn(), onSort: vi.fn(), onZoom: vi.fn(),
};
afterEach(() => { cleanup(); vi.clearAllMocks(); });

it('formats server rates, ROI estimates and status flags', () => {
  const rows = ['0.5973', '0.0000', '1.0000', null].map((value, i) => ({
    ...base, spu_pk: String(i), spu_id: 'TEST_' + i, effective_order_rate: value,
    uses_default_unit_cost: i === 0, ad_delivery: [{ code: 'active' }, { code: 'inactive' }, { code: 'unobserved' }, undefined][i],
    ad_system_breakeven_roi: i === 0 ? '1.50' : null, ad_system_breakeven_roi_status: 'estimated_known_costs',
  }));
  const { container } = render(<ProfitabilityTable {...props} rows={rows} meta={{ presentation: { default_cost_alert_message: 'TEST_cost' } }} />);
  expect([...container.querySelectorAll('tbody [data-field="effective_order_rate"]')].map(el => el.textContent)).toEqual(['59.73%', '0.00%', '100.00%', '—']);
  expect(screen.getAllByText('已上架')).toHaveLength(4);
  expect(screen.getByText('投广中')).toBeVisible();
  expect(screen.getByText('缺成本')).toHaveAttribute('title', 'TEST_cost');
  expect(screen.getByText('≈1.50')).toBeVisible();
});

it('targets the row shop for a cross-shop star and shows a non-interactive star for readers', async () => {
  const toggle = vi.fn();
  const rows = [{ ...base, shopPk: '8', shop_name: 'TEST_shop', isFocused: true }];
  const view = render(<ProfitabilityTable {...props} rows={rows} showShops toggle={toggle} />);
  await userEvent.click(screen.getByRole('button', { name: '取消关注 TEST 商品' }));
  expect(toggle).toHaveBeenCalledWith('TEST_SPU', true, '8');
  view.rerender(<ProfitabilityTable {...props} rows={rows} showShops />);
  expect(screen.getByRole('img', {name: '已关注'})).toBeVisible();
  expect(screen.queryByRole('button', {name: /取消关注/})).toBeNull();
});

it('keeps cross-shop selection separate by product PK even with identical external IDs', async () => {
  const rows = [{...base, spu_pk: '7'}, {...base, spu_pk: '8'}];
  render(<ProfitabilityTable {...props} rows={rows} showShops selected={['7']} />);
  const boxes = screen.getAllByRole('checkbox', {name: '导出选择 TEST_SPU'});
  expect(boxes[0]).toBeChecked();
  expect(boxes[1]).not.toBeChecked();
  await userEvent.click(screen.getByLabelText('全选本页商品'));
  expect(props.onSelect).toHaveBeenCalledWith('8', true, 'TEST_SPU');
});

it('copies exact IDs and zooms without selecting the row', async () => {
  const user = userEvent.setup();
  const url = '/TEST_image';
  render(<ProfitabilityTable {...props} showShops rows={[{ ...base, shop_name: 'TEST_shop', main_image_url: url }]} />);
  expect(screen.getByText('TEST_shop')).toBeVisible();
  await user.click(screen.getByLabelText('复制商品 ID TEST_SPU'));
  expect(await navigator.clipboard.readText()).toBe('TEST_SPU');
  await user.click(screen.getByLabelText('放大图片 TEST_SPU'));
  expect(props.onZoom).toHaveBeenCalledWith(url);
  expect(props.onSelect).not.toHaveBeenCalled();
});

it('preserves V15 coverage, loss styling, remote sort and focused header', async () => {
  const forecast_quality = { total_count: 4, covered_count: 1, estimated_count: 1, missing_count: 2, coverage_rate: '0.2500' };
  const rows = [{ ...base, net_profit: '-3.40', profit_status: 'loss', forecast_quality }];
  const view = render(<ProfitabilityTable {...props} rows={rows} modelProfit />);
  const label = screen.getByText('预测净利润 · V15');
  expect(label.title).toContain('按订单创建日');
  expect(sortLabel('net_profit', true)).toBe(label.textContent);
  const partial = screen.getByText('-3.40');
  expect(partial).toHaveClass('text-danger');
  expect(partial).toHaveTextContent(/3.40.*覆盖 25.00%.*补估 1 单.*部分汇总 · 2 单未计入/);
  expect(partial.title).toMatch(/1\/4 单，含取消/);
  await userEvent.click(label);
  expect(props.onSort).toHaveBeenCalledWith('net_profit', 'desc');
  view.rerender(<ProfitabilityTable {...props} rows={[{...base, net_profit:'0.00'}]} />);
  expect(screen.getByText('0.00')).toBeVisible();
  expect(screen.getByText(sortLabel('net_profit'))).toHaveTextContent('净利润');
  expect(screen.queryByText('预测净利润 · V15')).toBeNull();
});

it('toggles all six price columns and uses API keys for keyboard sorting', async () => {
  const rows = [{ ...base, priceStats: { purchase: { mean: '32.00', estimated: true } } }];
  const view = render(<ProfitabilityTable {...props} rows={rows} />);
  expect(screen.queryByText('采购价平均值')).toBeNull();
  view.rerender(<ProfitabilityTable {...props} rows={rows} prices />);
  expect(screen.getAllByRole('columnheader')).toHaveLength(20);
  expect(screen.getByText(/≈32/)).toBeVisible();
  const header = screen.getByText('采购价平均值').closest('th')!;
  header.focus();
  await userEvent.keyboard('{Enter}');
  expect(props.onSort).toHaveBeenCalledWith('purchasePriceMean', 'asc');
  view.rerender(<ProfitabilityTable {...props} rows={rows} />);
  expect(screen.queryByText('采购价平均值')).toBeNull();
});

it('only reports changed ids when selecting the page', async () => {
  const rows = [base, { ...base, spu_id: 'TEST_2', spu_pk: '2' }];
  render(<ProfitabilityTable {...props} selected={[base.spu_id]} rows={rows} />);
  fireEvent.click(screen.getByLabelText('全选本页商品'));
  expect(props.onSelect.mock.calls).toEqual([['TEST_2', true]]);
});

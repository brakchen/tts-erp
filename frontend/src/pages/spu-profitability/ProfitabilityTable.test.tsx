import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { createSelectionStore, ProfitabilityTable, sortLabel } from './ProfitabilityTable';
import type { ProfitRow } from './contracts';

vi.mock('./native-hint', () => ({ ensureNativeHintSupport: vi.fn().mockResolvedValue(undefined) }));

const base: ProfitRow = { spu_pk: '1', spu_id: 'TEST_SPU', title: 'TEST 商品', status: 'ACTIVATE', main_image_url: null };
const props = {
  rows: [base], sort: 'net_profit', order: 'asc' as const, prices: false, meta: {}, selected: [],
  onSelect: vi.fn(), onSort: vi.fn(), onZoom: vi.fn(),
};
afterEach(() => { cleanup(); vi.clearAllMocks(); });

it('formats server rates, ROI estimates and status flags', async () => {
  const rows = ['0.5973', '0.0000', '1.0000', null].map((value, i) => ({
    ...base, spu_pk: String(i), spu_id: 'TEST_' + i, effective_order_rate: value,
    uses_default_unit_cost: i === 0, ad_delivery: [{ code: 'active' }, { code: 'inactive' }, { code: 'unobserved' }, undefined][i],
    ad_system_breakeven_roi: i === 0 ? '1.50' : null, ad_system_breakeven_roi_status: 'estimated_known_costs',
  }));
  const { container } = render(<ProfitabilityTable {...props} rows={rows} meta={{ presentation: { default_cost_alert_message: 'TEST_cost' } }} />);
  expect([...container.querySelectorAll('[role="gridcell"][data-field="effective_order_rate"]')].map(el => el.textContent)).toEqual(['59.73%', '0.00%', '100.00%', '—']);
  expect(screen.getAllByText('已上架')).toHaveLength(4);
  expect(screen.getByText('投广中')).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: '查看缺成本口径，缺成本' }));
  expect(await screen.findByRole('dialog', { name: '缺成本口径' })).toHaveTextContent('TEST_cost');
  expect(screen.getByText('≈1.50')).toBeVisible();
});

it('omits product titles and focus markers from detail rows', () => {
  const rows = [{ ...base, shopPk: '8', shop_name: 'TEST_shop', isFocused: true }];
  render(<ProfitabilityTable {...props} rows={rows} showShops />);
  expect(screen.queryByText('TEST 商品')).toBeNull();
  expect(screen.queryByRole('button', { name: /关注/ })).toBeNull();
  expect(screen.queryByRole('img', { name: '已关注' })).toBeNull();
  expect(screen.getByText('TEST_SPU')).toBeVisible();
  expect(screen.getByText('TEST_shop')).toBeVisible();
});

it('copies exact IDs and zooms without selecting the row', async () => {
  const user = userEvent.setup({ delay: null });
  const url = '/TEST_image';
  render(<ProfitabilityTable {...props} showShops rows={[{ ...base, shop_name: 'TEST_shop', main_image_url: url }]} />);
  expect(screen.getByText('TEST_shop')).toBeVisible();
  await user.click(screen.getByLabelText('复制商品 ID TEST_SPU'));
  expect(await navigator.clipboard.readText()).toBe('TEST_SPU');
  await user.click(screen.getByLabelText('放大图片 TEST_SPU'));
  expect(props.onZoom).toHaveBeenCalledWith(url);
  expect(props.onSelect).not.toHaveBeenCalled();
});

it('wires a native V15 coverage toggletip only for incomplete rows, preserving loss styling and remote sort', async () => {
  const forecast_quality = { total_count: 4, covered_count: 1, estimated_count: 1, missing_count: 2, coverage_rate: '0.2500' };
  const rows = [{ ...base, net_profit: '-3.40', profit_status: 'loss', forecast_quality }];
  const view = render(<ProfitabilityTable {...props} rows={rows} modelProfit />);
  const label = screen.getByText('预测净利润 · V15');
  expect(label.closest('[aria-description]')).toHaveAttribute('aria-description', expect.stringContaining('按订单创建日'));
  expect(sortLabel('net_profit', true)).toBe(label.textContent);
  expect(screen.getByText('-3.40')).toHaveClass('text-danger');
  const trigger = screen.getByRole('button', { name: /预测净利覆盖情况/ });
  const hintId = trigger.getAttribute('interestfor')!;
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  expect(trigger).toHaveAttribute('popovertarget', hintId);
  expect(trigger).toHaveAttribute('popovertargetaction', 'show');
  trigger.focus();
  expect(trigger).toHaveFocus();
  expect(view.container.querySelector('[data-field="net_profit"] small')).toBeNull();
  const tip = document.getElementById(hintId)!;
  expect(tip).toHaveAttribute('popover', 'hint');
  expect(tip).toHaveAttribute('role', 'tooltip');
  expect(tip).toHaveTextContent('覆盖 25.00%（1/4 单，含取消）');
  expect(tip).toHaveTextContent('补估 1 单');
  expect(tip).toHaveTextContent('部分汇总 · 2 单未计入');
  const opened = new Event('toggle');
  Object.defineProperty(opened, 'newState', { value: 'open' });
  fireEvent(tip, opened);
  expect(trigger).toHaveAttribute('aria-expanded', 'true');
  const closed = new Event('toggle');
  Object.defineProperty(closed, 'newState', { value: 'closed' });
  fireEvent(tip, closed);
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  await userEvent.click(label);
  expect(props.onSort).toHaveBeenCalledWith('net_profit', 'desc');

  const completeQuality = { total_count: 4, covered_count: 4, estimated_count: 1, missing_count: 0, coverage_rate: '1' };
  view.rerender(<ProfitabilityTable {...props} rows={[{ ...base, net_profit: '0.00', forecast_quality: completeQuality }]} modelProfit />);
  expect(screen.getByText('0.00')).toBeVisible();
  expect(screen.queryByRole('button', { name: /预测净利覆盖情况/ })).toBeNull();
  expect(screen.queryByRole('tooltip')).toBeNull();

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
  const header = screen.getByText('采购价平均值').closest<HTMLElement>('[role="columnheader"]')!;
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

it('batches range selection into one store notification per change', () => {
  const store = createSelectionStore([]);
  let notifications = 0;
  store.subscribe(() => { notifications += 1; });
  store.updateMany(['TEST_A', 'TEST_B', 'TEST_C'], true);
  expect(notifications).toBe(1);
  expect(store.count(['TEST_A', 'TEST_B', 'TEST_C'])).toBe(3);
  store.updateMany(['TEST_A', 'TEST_B'], false);
  expect(notifications).toBe(2);
  expect(store.count(['TEST_A', 'TEST_B', 'TEST_C'])).toBe(1);
  store.updateMany(['TEST_A', 'TEST_B'], false);
  expect(notifications).toBe(2);
});

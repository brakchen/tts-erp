import { cleanup, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { compareDecimals, displayPercent, displayValue, priceValue, Summary } from './Summary';

afterEach(() => { cleanup(); toastQueue.clear(); });

function expectProfitHeadlines(modelProfit = false) {
  const profit = screen.getByLabelText('利润');
  const current = within(profit).getByRole('group', { name: '当前' });
  // 2026-12-14 focused 页恢复 V15 预计净利润：预计最终组始终渲染（统计投影中的预计净收入仅 modelProfit 渲染）。
  const projected = within(profit).getByRole('group', { name: '预计最终' });
  expect(current.compareDocumentPosition(projected) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  for (const [group, labels, fields] of [
    [current, ['当前净利润', '净收入'], ['sum-net-profit', 'sum-net-revenue']],
    [projected, modelProfit ? ['预测净利润 · V15', '预计净收入'] : ['预计净利润'], modelProfit ? ['sum-projected-net-profit', 'sum-projected-net-revenue'] : ['sum-projected-net-profit']],
  ] as const) {
    const headline = group.querySelector('.erp-profit-metrics');
    expect(headline).toBeVisible();
    expect(Array.from(group.querySelectorAll('dt'), node => node.textContent)).toEqual(labels);
    expect(Array.from(headline!.querySelectorAll('dd'), node => node.id)).toEqual(fields);
    expect(group).not.toHaveTextContent(/采购成本|商品广告费|整店广告费|预计货本/);
  }
}

it('rounds displayed decimals to two places without losing large integer digits', () => {
  expect(displayValue('90071992547409931.0001')).toBe('90,071,992,547,409,931.00');
  expect(displayValue('90071992547409931.995')).toBe('90,071,992,547,409,932.00');
  expect(displayValue('90071992547409931')).toBe('90,071,992,547,409,931');
  expect(displayValue('1.004')).toBe('1.00'); expect(displayValue('1.005')).toBe('1.01');
  expect(displayValue('-1.005')).toBe('-1.01'); expect(displayValue('9.999')).toBe('10.00');
  expect(displayValue(null)).toBe('—'); expect(displayValue('')).toBe('—');
  expect(displayValue('0.0000')).toBe('0.00'); expect(displayValue('-0.004')).toBe('0.00');
  expect(displayValue(12)).toBe('12'); expect(displayValue('NaN')).toBe('—');
  expect(priceValue('0.0000', true)).toBe('≈0.00'); expect(priceValue('37.005', true)).toBe('≈37.01');
  expect(priceValue('', false)).toBe('—'); expect(priceValue(null, true)).toBe('—');
  expect(displayPercent('0.073456')).toBe('7.35%'); expect(displayPercent('0.073')).toBe('7.30%');
  expect(displayPercent('0.00005')).toBe('0.01%'); expect(displayPercent('-0.00004')).toBe('0.00%');
  expect(displayPercent(null)).toBe('—'); expect(displayPercent('NaN')).toBe('—');
});

it('renders null, empty and absent current or projected values as dashes', () => {
  render(<Summary data={{ items: [], total: 0, totals: { net_profit: null, projected_net_revenue: '', projected_future_full_loss_qty: undefined }, meta: { projection: null } }} />);
  for (const id of ['sum-gmv', 'sum-purchase-cost', 'sum-net-profit', 'sum-net-revenue', 'sum-refund-rate', 'sum-roi', 'sum-spend', 'sum-sales', 'sum-cancel-rate', 'sum-loss-rate']) {
    expect(document.getElementById(id)).toHaveTextContent(/^—$/);
  }
  expect(document.getElementById('sum-projected-net-revenue')).toBeNull();
  expect(document.getElementById('sum-projected-future-loss-qty')).toBeNull();
  expect(document.getElementById('sum-projected-net-profit')).toHaveTextContent(/^—$/);
});

it.each([
  ['461.2345', '461.23'],
  ['0.0000', '0.00'],
])('renders server net revenue %s in current profit', (netRevenue, displayed) => {
  render(<Summary data={{ items: [], total: 0, totals: { net_revenue: netRevenue }, meta: {} }} />);
  const profit = screen.getByLabelText('利润');
  expect(profit.querySelector('#sum-net-revenue')?.textContent).toBe(displayed);
  expect(within(profit).queryByText('缺少净收入合计，净利润按已有核算结果显示')).toBeNull();
});

it('groups the original server values into sales, costs and profit without deriving missing totals', async () => {
  render(<Summary data={{ items: [], total: 0, totals: { gmv: '1234.5678', effective_sales: '661.9793', spend: '270.2993', net_profit: '14.6395', projected_net_revenue: '412.5134', projected_net_profit: '-33.7859', roi_real: '1.71', roi_breakeven: '1.62', projected_roi_real: '1.46', projected_roi_breakeven: '1.67', ad_system_breakeven_roi: '2.86', ad_system_breakeven_roi_status: 'estimated_known_costs' }, meta: {} }} />);
  const sales = screen.getByLabelText('销售'); const costs = screen.getByLabelText('成本'); const profit = screen.getByLabelText('利润');
  expect(within(sales).getByText('1,234.57')).toBeInTheDocument();
  expect(sales.querySelector('#sum-sales')).toHaveTextContent('661.98');
  expect(costs.querySelector('#sum-spend')).toHaveTextContent('270.30');
  expect(profit.querySelector('#sum-net-profit')).toHaveTextContent('14.64');
  expect(screen.getAllByText('661.98')).toHaveLength(1);
  expect(screen.getAllByText('270.30')).toHaveLength(1);
  expect(costs.querySelector('#sum-purchase-cost')).toHaveTextContent('—');
  expect(screen.queryByText(/缺少采购成本合计/)).toBeNull();
  const user = userEvent.setup({ delay: null });
  await user.hover(document.body);
  await user.hover(within(costs).getByRole('button', { name: /查看采购成本口径/ }));
  expect(await screen.findByRole('tooltip')).toHaveTextContent('缺少采购成本合计');
  await user.keyboard('{Escape}');
  expect(profit.querySelector('#sum-net-revenue')).toHaveTextContent('—');
  await user.hover(document.body);
  await user.hover(within(profit).getByRole('button', { name: /查看净收入口径/ }));
  expect(await screen.findByText(/缺少净收入合计/)).toBeVisible();
  await user.keyboard('{Escape}');
  // 2026-12-14 恢复 V15 预计净利润展示（-33.79 为负值）；预计净收入为统计投影口径，保持隐藏（原断言保留在注释中）：
  // expect(within(profit).getByText('412.51')).toBeInTheDocument();
  expect(within(profit).queryByText('412.51')).toBeNull();
  expect(within(profit).getByText('-33.79')).toBeInTheDocument();
  const roi = within(profit).getByRole('group', { name: 'ROI对照' });
  expect(within(roi).getByLabelText('实际ROI与实际保本ROI对照')).toBeInTheDocument();
  expect(within(roi).getByLabelText('广告实际ROI与广告保本ROI对照')).toBeInTheDocument();
  expect(profit.querySelector('#sum-roi')).toHaveTextContent('1.71');
  expect(profit.querySelector('#sum-roi')).toHaveClass('text-accent');
  expect(profit.querySelector('#sum-roi-breakeven')).toHaveTextContent('1.62');
  expect(profit.querySelector('#sum-roi-breakeven')).not.toHaveClass('text-accent');
  expect(profit.querySelector('#sum-roi-breakeven')).not.toHaveClass('text-danger');
  expect(profit.querySelector('#sum-projected-roi')).toBeNull();
  expect(profit.querySelector('#sum-projected-breakeven-roi')).toBeNull();
  expect(profit.querySelector('#sum-projected-ad-roi')).toBeNull();
  expect(profit.querySelector('#sum-projected-ad-breakeven-roi')).toBeNull();
  expect(within(roi).queryByText('预计ROI')).toBeNull();
  expect(within(roi).queryByText('预计保本ROI')).toBeNull();
  expect(within(roi).queryByText('预计广告ROI')).toBeNull();
  expect(within(roi).queryByText('预计广告保本ROI')).toBeNull();
  expect(profit.querySelector('#sum-roi-ad')).toHaveTextContent('≈2.86');
  expect(profit.querySelector('#sum-roi-ad-actual')).toHaveTextContent('—');
  expect(profit.querySelector('#sum-roi-ad-actual')).not.toHaveClass('text-accent');
  expect(profit.querySelector('#sum-roi-ad-actual')).not.toHaveClass('text-danger');
  expect(within(profit).queryByRole('grid', { name: '当前与预计最终对比' })).toBeNull();
  expect(within(sales).queryByText('预计净收入')).toBeNull();
  expect(within(costs).queryByText('预计净收入')).toBeNull();
  expect(within(costs).queryByText('预计新增全损')).toBeNull();
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：预计新增全损（件）敞口行随投影下线隐藏，原断言：
  // expect(within(profit).getByText('预计新增全损（件）')).toBeInTheDocument();
  expect(within(profit).queryByText('预计新增全损（件）')).toBeNull();
});

it('keeps focused zero and missing projections distinct from the current profit and legacy hints', async () => {
  const meta = { profit_basis: 'model_projection', presentation: { summary_hints: { projected_net_profit: 'TEST 旧样本利润' } } };
  const totals = { net_profit: '-9.25', profit_status: 'loss', projected_net_revenue: '33.25', projected_net_profit: null };
  const view = render(<Summary data={{ items: [], total: 0, meta, totals }} />);
  expectProfitHeadlines();
  expect(document.getElementById('sum-net-profit')).toHaveClass('text-danger');
  // 2026-12-14 恢复 V15 预计净利润展示（预计净收入为统计投影口径，保持隐藏，原断言保留在注释中）：
  // expect(document.getElementById('sum-projected-net-revenue')).toHaveTextContent('33.25');
  expect(document.getElementById('sum-projected-net-revenue')).toBeNull();
  const projected = document.getElementById('sum-projected-net-profit');
  expect(projected).toHaveTextContent(/^—$/);
  view.rerender(<Summary data={{ items: [], total: 0, meta, totals: { ...totals, projected_net_profit: '0.0000' } }} />);
  expect(projected).toHaveTextContent(/^0\.00$/);
  expect(projected).not.toHaveClass('text-accent');
  expect(projected).not.toHaveClass('text-danger');
  expect(document.getElementById('sum-net-profit')).not.toHaveClass('text-accent');
  await userEvent.click(screen.getByRole('button', { name: '查看利润与 ROI 口径' }));
  const dialog = await screen.findByRole('dialog');
  // 2026-12-14 恢复口径弹窗预计净利润条目（hint 为 focusedProfitHint 注入，覆盖服务端旧值）：
  expect(dialog).toHaveTextContent(/预计净利润.*整店.*V15.*广告费只扣一次.*30\/90 天样本/);
  expect(dialog).not.toHaveTextContent('TEST 旧样本利润');
  expect(within(dialog).queryByLabelText('利润扣减明细')).toBeNull();
});

it('separates the reporting dates from the server sample and keeps the sample inside profit', () => {
  const data = { items: [], total: 0, totals: {}, meta: { projection: { calculated_at: '2026-11-25T18:00:00Z', sample_start: '2026-10-20', sample_end: '2026-11-18', lookback_days: 30, maturity_lag_days: 7 } } };
  const view = render(<Summary data={data} scope="2026-11-19 ~ 2026-11-25" projectionControl={<button type="button">TEST 样本切换</button>} />);
  const profit = screen.getByLabelText('利润');
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：历史预测依据 region 与样本切换按钮随投影下线隐藏，原断言：
  // const sample = screen.getByRole('region', { name: '历史预测依据' });
  // expect(profit).toContainElement(sample);
  // expect(within(sample).getByText('按当前时间回看')).toBeInTheDocument();
  // expect(within(sample).getByText('计算日 2026-11-26')).toBeInTheDocument();
  // expect(within(sample).getByText('2026-10-20 ~ 2026-11-18')).toBeVisible();
  // expect(within(profit).getByRole('button', { name: 'TEST 样本切换' })).toBeInTheDocument();
  // expect(within(sample).queryByRole('button', { name: 'TEST 样本切换' })).toBeNull();
  // expect(within(sample).queryByText(/SPU 范围/)).toBeNull();
  expect(screen.queryByRole('region', { name: '历史预测依据' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'TEST 样本切换' })).toBeNull();
  view.rerender(<Summary data={data} scope="2026-10-01 ~ 2026-10-31" />);
  expect(screen.getByText('2026-10-01 ~ 2026-10-31 · CNY')).toBeInTheDocument();
});

it('renders full-scope purchase cost and its loss subset directly from the server', () => {
  const totals = { cogs_total: '2060.0000', strict_full_loss_cost: '200.0000', net_revenue: '3000.0000', spend: '100.0000', net_profit: '840.0000' };
  const view = render(<Summary data={{ items: [{ spu_pk: '1', spu_id: 'TEST_PAGE', title: null, status: null, main_image_url: null, cogs_total: '20.0000' }], total: 10, totals, meta: {} }} />);
  const costs = screen.getByLabelText('成本');
  expect(costs.querySelector('#sum-purchase-cost')).toHaveTextContent('2,060.00');
  expect(within(costs).getByText('含全损成本')).toBeInTheDocument();
  expect(costs.querySelector('#sum-full-loss-cost')).toHaveTextContent('200.00');
  expect(document.getElementById('sum-net-revenue')).toHaveTextContent('3,000.00');
  expect(document.getElementById('sum-net-profit')).toHaveTextContent('840.00');
  expect(within(costs).queryByText(/缺少采购成本合计/)).toBeNull();
  view.rerender(<Summary data={{ items: [], total: 0, totals: { cogs_total: '0.0000', strict_full_loss_cost: '0.0000', net_revenue: '0.0000' }, meta: {} }} />);
  expect(costs.querySelector('#sum-purchase-cost')).toHaveTextContent('0.00');
  expect(document.getElementById('sum-net-revenue')).toHaveTextContent('0.00');
});

it('keeps the server default-cost warning out of the cost card', () => {
  render(<Summary data={{ items: [], total: 1, totals: { cogs_total: '40.0000' }, meta: { warnings: ['default_unit_cost_used'], presentation: { default_cost_alert_message: 'TEST 缺价按后端默认单价估算' } } }} />);
  expect(within(screen.getByLabelText('成本')).queryByText(/采购成本含估算/)).toBeNull();
});

it('keeps focused SPUs on the original net profit field with the shared headline order', () => {
  render(<Summary data={{ items: [], total: 0, totals: { current_net_profit: '-50.00', net_revenue: '661.9793', net_profit: '14.6395', profit_status: 'profit', projected_net_revenue: '412.5134', projected_net_profit: '33.7859', roi_real: '1.71', roi_breakeven: '1.62' }, meta: {} }} />);
  expectProfitHeadlines();
  expect(screen.queryByText('-50.00')).toBeNull();
  const profit = screen.getByLabelText('利润');
  const roi = within(profit).getByRole('group', { name: 'ROI对照' });
  expect(profit.querySelector('#sum-net-profit')).toHaveTextContent('14.64');
  expect(profit.querySelector('#sum-net-profit')).toHaveClass('text-accent');
  expect(profit.querySelector('#sum-net-revenue')).toHaveTextContent('661.98');
  expect(profit.querySelector('#sum-net-revenue')).not.toHaveClass('text-accent');
  expect(profit.querySelector('#sum-net-revenue')).not.toHaveClass('text-danger');
  // 2026-12-14 恢复 V15 预计净利润展示；预计净收入为统计投影口径，保持隐藏（原断言保留在注释中）：
  expect(profit.querySelector('#sum-projected-net-profit')).toHaveTextContent('33.79');
  expect(profit.querySelector('#sum-projected-net-profit')).toHaveClass('text-accent');
  // expect(profit.querySelector('#sum-projected-net-revenue')).toHaveTextContent('412.51');
  // expect(profit.querySelector('#sum-projected-net-revenue')).not.toHaveClass('text-accent');
  // expect(profit.querySelector('#sum-projected-net-revenue')).not.toHaveClass('text-danger');
  expect(profit.querySelector('#sum-projected-net-revenue')).toBeNull();
  expect(roi).not.toContainElement(profit.querySelector('#sum-net-profit'));
  expect(roi).not.toContainElement(profit.querySelector('#sum-net-revenue'));
  expect(roi).not.toContainElement(profit.querySelector('#sum-projected-net-profit'));
  expect(profit.querySelector('#sum-roi')).toHaveTextContent('1.71');
  expect(profit.querySelector('#sum-roi')).toHaveClass('text-accent');
  expect(within(profit).queryByRole('grid', { name: '当前与预计最终对比' })).toBeNull();
  expect(within(profit).queryByText('盈利')).toBeNull();
  expect(profit.querySelector('.erp-overview-comparison')).not.toBeNull();
  expect(profit.querySelector('.erp-profit-metrics #sum-net-profit')).not.toBeNull();
});

it('colors losses in danger and does not treat missing or zero projected profit as a loss', () => {
  const view = render(<Summary data={{ items: [], total: 0, totals: { net_revenue: '-12.3456', net_profit: '-10.5000', profit_status: 'loss', projected_net_revenue: '-4.0000', projected_net_profit: '-33.7859' }, meta: {} }} />);
  const profit = screen.getByLabelText('利润');
  expect(profit.querySelector('#sum-net-profit')).toHaveClass('text-danger');
  // 2026-12-14 恢复 V15 预计净利润展示；预计净收入为统计投影口径，保持隐藏（原断言保留在注释中）：
  expect(profit.querySelector('#sum-projected-net-profit')).toHaveClass('text-danger');
  // expect(profit.querySelector('#sum-projected-net-revenue')).toHaveClass('text-danger');
  expect(profit.querySelector('#sum-projected-net-revenue')).toBeNull();
  expect(within(profit).queryByText('亏损')).toBeNull();
  view.rerender(<Summary data={{ items: [], total: 0, totals: { net_profit: '0.0000', profit_status: 'break_even', projected_net_profit: '', projected_net_revenue: '-0.0000' }, meta: {} }} />);
  expect(document.getElementById('sum-projected-net-profit')).toHaveTextContent('—');
  expect(document.getElementById('sum-projected-net-profit')).not.toHaveClass('text-danger');
  expect(document.getElementById('sum-projected-net-profit')).not.toHaveClass('text-accent');
  // expect(document.getElementById('sum-projected-net-revenue')).toHaveTextContent('0.00');
  expect(document.getElementById('sum-projected-net-revenue')).toBeNull();
  expect(within(profit).queryByText('持平')).toBeNull();
});

it('compares ROI decimal strings without converting them to Number', () => {
  expect(compareDecimals('1.71', '1.62')).toBe(1);
  expect(compareDecimals('1.10', '1.1')).toBe(0);
  expect(compareDecimals('1.699', '1.70')).toBe(-1);
  expect(compareDecimals('-0.00', '0.000')).toBe(0);
  expect(compareDecimals('90071992547409913.10', '90071992547409913.09')).toBe(1);
  expect(compareDecimals('90071992547409913.09', '90071992547409913.1')).toBe(-1);
  expect(compareDecimals(null, '1.62')).toBeUndefined();
  expect(compareDecimals('1.71', '')).toBeUndefined();
  expect(compareDecimals('NaN', '1')).toBeUndefined();
});

it('colors actual ROI against breakeven and leaves missing pairs neutral', () => {
  const view = render(<Summary data={{ items: [], total: 0, totals: { roi_real: '1.50', roi_breakeven: '1.5000', projected_roi_real: '0.90', projected_roi_breakeven: '1.00', ad_system_actual_roi: '1.10', ad_system_breakeven_roi: '1.20', projected_ad_system_actual_roi: '2.00', projected_ad_system_breakeven_roi: '1.50' }, meta: {} }} />);
  const profit = screen.getByLabelText('利润');
  expect(profit.querySelector('#sum-roi')).toHaveClass('text-accent');
  expect(profit.querySelector('#sum-roi-ad-actual')).toHaveClass('text-danger');
  expect(profit.querySelector('#sum-roi-breakeven')).not.toHaveClass('text-accent');
  expect(profit.querySelector('#sum-roi-breakeven')).not.toHaveClass('text-danger');
  expect(profit.querySelector('#sum-roi-ad')).not.toHaveClass('text-accent');
  expect(profit.querySelector('#sum-roi-ad')).not.toHaveClass('text-danger');
  expect(within(profit).getByText('实际ROI')).toBeInTheDocument();
  expect(within(profit).getByText('实际保本ROI')).toBeInTheDocument();
  expect(within(profit).getByText('广告实际ROI')).toBeInTheDocument();
  expect(within(profit).getByText('广告保本ROI')).toBeInTheDocument();
  expect(within(profit).queryByText('预计ROI')).toBeNull();
  expect(within(profit).queryByText('预计保本ROI')).toBeNull();
  expect(within(profit).queryByText('预计广告ROI')).toBeNull();
  expect(within(profit).queryByText('预计广告保本ROI')).toBeNull();
  expect(document.getElementById('sum-projected-roi')).toBeNull();
  expect(document.getElementById('sum-projected-breakeven-roi')).toBeNull();
  expect(document.getElementById('sum-projected-ad-roi')).toBeNull();
  expect(document.getElementById('sum-projected-ad-breakeven-roi')).toBeNull();
  view.rerender(<Summary data={{ items: [], total: 0, totals: { roi_real: '1.71', roi_breakeven: null, projected_roi_real: '', projected_roi_breakeven: '1.67', ad_system_actual_roi: '1.84', ad_system_breakeven_roi: '', ad_system_breakeven_roi_status: 'estimated_known_costs' }, meta: {} }} />);
  expect(document.getElementById('sum-roi')).not.toHaveClass('text-accent');
  expect(document.getElementById('sum-roi')).not.toHaveClass('text-danger');
  expect(document.getElementById('sum-roi-ad-actual')).not.toHaveClass('text-accent');
  expect(document.getElementById('sum-roi-ad-actual')).not.toHaveClass('text-danger');
  expect(document.getElementById('sum-roi-ad')).toHaveTextContent(/^—$/);
});

it('renders the delivered-sample basis metrics in the projection card', () => {
  const totals = { projection_delivered_basis_order_count: 353, projection_delivered_full_loss_order_count: 72, delivered_full_loss_rate: '0.2040' };
  render(<Summary data={{ items: [], total: 0, totals, meta: { projection: null } }} />);
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：历史预测依据卡整体隐藏，原断言：
  // const sample = screen.getByRole('region', { name: '历史预测依据' });
  // expect(within(sample).getByText('已送达样本单')).toBeInTheDocument();
  // expect(within(sample).getByText('全损单')).toBeInTheDocument();
  // expect(within(sample).getByText('订单全损率')).toBeInTheDocument();
  // expect(within(sample).queryByText(/已完结/)).toBeNull();
  // expect(sample.querySelector('#sum-projection-delivered-basis-orders')).toHaveTextContent('353');
  // expect(sample.querySelector('#sum-projection-delivered-loss-orders')).toHaveTextContent('72');
  // expect(sample.querySelector('#sum-projection-delivered-full-loss-rate')).toHaveTextContent('20.40%');
  expect(screen.queryByRole('region', { name: '历史预测依据' })).toBeNull();
  expect(document.getElementById('sum-projection-delivered-basis-orders')).toBeNull();
  expect(document.getElementById('sum-projection-delivered-loss-orders')).toBeNull();
  expect(document.getElementById('sum-projection-delivered-full-loss-rate')).toBeNull();
});

it('compares current profit with one V15 forecast and keeps cost breakdowns in help', async () => {
  const totals = {
    current_net_profit: '13.7500', net_revenue: '320.00', cogs_total: '210.00', spend: '96.25',
    net_profit: '-187.4500', profit_status: 'loss', projected_net_profit: '-187.4500', projected_net_revenue: '144.00',
    projected_cogs_total: '220.00', forecast_ad_spend: '111.45', roi_real: '2.20', projected_roi_real: '55.55',
    projected_future_full_loss_qty: '2.50', unsettled_order_count: 12,
  };
  const meta = { presentation: { summary_hints: { net_profit: 'TEST 旧口径', projected_net_profit: 'TEST 旧预测' } } };
  render(<Summary modelProfit data={{ items: [], total: 1, totals, meta }} />);
  expect(screen.getAllByText('-187.45')).toHaveLength(1);
  expect(screen.getAllByText('13.75')).toHaveLength(1);
  expect(screen.getAllByText('2.20')).toHaveLength(1);
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：历史风险参考 region 随投影下线隐藏，原断言：
  // const sample = screen.getByRole('region', { name: '历史风险参考' });
  // expect(sample).toHaveTextContent(/回看天数仅用于全损风险参考.*不影响 V15 预测净利润和预计净收入/);
  // expect(sample).toContainElement(document.getElementById('sum-projected-future-loss-qty'));
  expect(screen.queryByRole('region', { name: '历史风险参考' })).toBeNull();
  expect(screen.getByText('当前经营 ROI')).toBeVisible();
  expect(screen.queryByText('55.55')).toBeNull();
  expectProfitHeadlines(true);
  expect(document.getElementById('sum-net-profit')).toHaveTextContent('13.75');
  expect(document.getElementById('sum-net-revenue')).toHaveTextContent('320.00');
  // 2026-12-14 恢复 V15 预计净利润展示：
  expect(document.getElementById('sum-projected-net-profit')).toHaveTextContent('-187.45');
  expect(document.getElementById('sum-projected-net-revenue')).toHaveTextContent('144.00');
  expect(document.getElementById('sum-projected-net-profit')).toHaveClass('text-danger');
  expect(document.getElementById('sum-projected-net-revenue')).not.toHaveClass('text-danger');
  expect(document.getElementById('sum-net-profit')).toHaveClass('text-accent');
  expect(document.getElementById('sum-roi')).toHaveTextContent('2.20');
  await userEvent.click(screen.getByRole('button', { name: /查看预测净利润 · V15口径/ }));
  const dialog = await screen.findByRole('dialog');
  expect(dialog).toHaveTextContent(/订单创建日.*已结算.*未结清.*越南昨日正式 V15 客观预测.*销售额占比分摊.*销售额缺失或为零时按件数分摊.*广告费只扣一次.*—/);
  expect(dialog).not.toHaveTextContent('TEST 旧口径');
});

it('moves the model cost and store ad figures into the profit explanation', async () => {
  const totals = { current_net_profit: '-4.00', cogs_total: '210.00', spend: '96.25', projected_net_profit: '6.00', net_profit: '6.00',
    profit_status: 'profit', projected_cogs_total: '220.00', forecast_ad_spend: '111.45' };
  render(<Summary modelProfit data={{ items: [], total: 1, totals, meta: {} }} />);
  expect(document.getElementById('sum-net-profit')).toHaveClass('text-danger');
  // 2026-12-14 恢复 V15 预计净利润展示：
  expect(document.getElementById('sum-projected-net-profit')).toHaveClass('text-accent');
  expect(screen.queryByText('220.00')).toBeNull();
  expect(screen.queryByText('111.45')).toBeNull();
  await userEvent.click(screen.getByRole('button', { name: '查看利润与 ROI 口径' }));
  const dialog = await screen.findByRole('dialog');
  const deductions = within(dialog).getByLabelText('利润扣减明细');
  expect(deductions.querySelector('#sum-current-cogs')).toHaveTextContent('210.00');
  expect(deductions.querySelector('#sum-projected-cogs')).toHaveTextContent('220.00');
  expect(deductions.querySelector('#sum-current-ad-spend')).toHaveTextContent('96.25');
  expect(deductions.querySelector('#sum-forecast-ad-spend')).toHaveTextContent('111.45');
});

it('displays V15 coverage and labels partial profit using the whole selection, even on an empty page', async () => {
  const totals = { net_profit: '-9.00', projected_net_profit: '-9.00', forecast_quality: { total_count: 10, covered_count: 7, estimated_count: 2, missing_count: 1, coverage_rate: '0.7000' } };
  render(<><Summary modelProfit data={{ items: [], total: 4, totals, meta: { sources: { basis: 'daily' } } }} /><Toast.Provider /></>);
  expect(within(screen.getByLabelText('经营概览')).queryByText(/覆盖 70/)).toBeNull();
  const user = userEvent.setup({ delay: null });
  await user.hover(document.body);
  await user.hover(screen.getByRole('button', { name: /查看预测净利润 · V15口径/ }));
  const tip = await screen.findByRole('tooltip');
  expect(tip).toHaveTextContent('覆盖 70.00%（7/10 单，含取消）');
  expect(tip).toHaveTextContent('V15 预测或按订单证据补估');
  expect(tip).toHaveTextContent('补估 2 单');
  const noticeTitle = await screen.findByText('预测与广告更新情况');
  expect(noticeTitle.closest('[data-slot="toast"]')).toHaveTextContent('部分汇总 · 1 单未计入');
  expect(document.getElementById('sum-projected-net-profit')).toHaveClass('underline');
  expect(document.getElementById('sum-net-profit')).toHaveTextContent('—');
  // 2026-12-14 恢复投影 id：
  expect(document.getElementById('sum-projected-net-profit')).toHaveTextContent('-9.00');
  expect(document.getElementById('sum-projected-net-revenue')).toHaveTextContent('—');
});

it('never fills unavailable V15 profit with the current value or a sum of visible rows', () => {
  const items = [{ spu_pk: '1', spu_id: 'TEST_SPU', title: null, status: null, main_image_url: null, net_profit: '29.50' }];
  const totals = { net_profit: null, projected_net_profit: null, current_net_profit: '0.00', forecast_ad_spend: '24.00', profit_status: 'unavailable' };
  render(<Summary modelProfit data={{ items, total: 4, totals, meta: {} }} />);
  expect(document.getElementById('sum-projected-net-profit')).not.toHaveClass('text-danger');
  // 2026-12-14 恢复投影 id（V15 预测值缺失时显示 —，不用当前值或行和填充）：
  expect(document.getElementById('sum-projected-net-profit')).toHaveTextContent('—');
  expect(document.getElementById('sum-net-profit')).toHaveTextContent('0.00');
  expect(document.getElementById('sum-net-revenue')).toHaveTextContent('—');
  expect(document.getElementById('sum-projected-net-revenue')).toHaveTextContent('—');
  expect(screen.queryByText('24.00')).toBeNull();
  expect(document.getElementById('sum-net-profit')).not.toHaveClass('text-danger');
  expect(screen.queryByText('29.50')).toBeNull();
});

it('keeps profit, ROI and incomplete coverage visible when detail metrics are collapsed', async () => {
  const totals = { total_orders: 19, refund_order_count: 2, strict_full_loss_order_count: 1, domestic_cancelled_order_count: 3,
    forecast_quality: { total_count: 19, covered_count: 18, estimated_count: 0, missing_count: 1, coverage_rate: '0.9474' } };
  render(<><Summary modelProfit data={{ items: [], total: 0, totals, meta: { sources: { basis: 'daily' } } }} /><Toast.Provider /></>);
  const risk = screen.getByRole('region', { name: '订单风险' });
  expect(risk.querySelector('#sum-refund-count')).toHaveTextContent('2');
  expect(risk.querySelector('#sum-loss-qty')).toHaveTextContent('1');
  expect(risk.querySelector('#sum-cancel-count')).toHaveTextContent('3');
  expect(within(screen.getByLabelText('销售')).getByText('19')).toBeVisible();
  const toggle = screen.getByRole('button', { name: '收起明细指标' });
  await userEvent.click(toggle);
  expect(toggle).toHaveAttribute('aria-expanded', 'false');
  expect(risk).not.toBeVisible();
  expectProfitHeadlines(true);
  expect(screen.getByRole('group', { name: 'ROI对照' })).toBeVisible();
  const noticeTitle = await screen.findByText('预测与广告更新情况');
  expect(noticeTitle.closest('[data-slot="toast"]')).toHaveTextContent('部分汇总 · 1 单未计入');
  expect(within(screen.getByLabelText('经营概览')).queryByText('部分汇总 · 1 单未计入')).toBeNull();
  await userEvent.click(screen.getByRole('button', { name: '展开明细指标' }));
  expect(risk).toBeVisible();
});

it('puts collection time and ROI explanations on the respective numbers while keeping delays visible', async () => {
  const sources = { basis: 'intraday', cutoff: '2026-12-14T12:00:00Z', ads: { latest: '2026-12-14T11:50:00Z', stale: 2 } };
  render(<><Summary modelProfit data={{ items: [], total: 0, totals: { spend: '36.50', roi_real: '3.05' }, meta: { sources } }} /><Toast.Provider /></>);
  const noticeTitle = await screen.findByText('预测与广告更新情况');
  const notice = noticeTitle.closest('[data-slot="toast"]');
  expect(notice).toHaveTextContent('2 家店广告采集已超过 90 分钟');
  expect(notice).toHaveTextContent('广告最近采集 2026/12/14 18:50');
  expect(within(screen.getByLabelText('经营概览')).queryByText(/2 家店广告采集已超过 90 分钟/)).toBeNull();
  const user = userEvent.setup({ delay: null });
  await user.hover(document.body);
  await user.hover(screen.getByText('36.50'));
  expect(await screen.findByRole('tooltip')).toHaveTextContent('广告最近采集 2026/12/14 18:50');
  await user.keyboard('{Escape}');
  await user.hover(document.body);
  await user.hover(screen.getByText('3.05'));
  expect(await screen.findByText(/实际 ROI 使用/)).toBeVisible();
});

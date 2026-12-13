import { cleanup, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import userEvent from '@testing-library/user-event';
import { compareDecimals, displayPercent, displayValue, priceValue, Summary } from './Summary';

afterEach(cleanup);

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
  for (const id of ['sum-gmv', 'sum-purchase-cost', 'sum-net-profit', 'sum-net-revenue', 'sum-refund-rate', 'kpi-net-profit', 'kpi-roi-real', 'kpi-spend', 'kpi-effective-sales', 'kpi-refund-rate']) {
    expect(document.getElementById(id)).toHaveTextContent(/^—$/);
  }
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：投影 id 不再渲染，原断言：
  // for (const id of ['sum-projected-net-revenue', 'sum-projected-future-loss-qty', 'kpi-projected-net-profit']) {
  //   expect(document.getElementById(id)).toHaveTextContent(/^—$/);
  // }
  expect(document.getElementById('sum-projected-net-revenue')).toBeNull();
  expect(document.getElementById('sum-projected-future-loss-qty')).toBeNull();
  expect(document.getElementById('kpi-projected-net-profit')).toBeNull();
});

it.each([
  ['461.2345', '461.23'],
  ['0.0000', '0.00'],
])('renders server net revenue %s in current profit', (netRevenue, displayed) => {
  render(<Summary data={{ items: [], total: 0, totals: { net_revenue: netRevenue }, meta: {} }} />);
  const profit = screen.getByLabelText('利润');
  expect(profit.querySelector('#sum-net-revenue')?.textContent).toBe(displayed);
  expect(within(profit).queryByText('未提供汇总；净利润为服务端结果')).toBeNull();
});

it('groups the original server values into sales, costs and profit without deriving missing totals', () => {
  render(<Summary data={{ items: [], total: 0, totals: { gmv: '1234.5678', effective_sales: '661.9793', spend: '270.2993', net_profit: '14.6395', projected_net_revenue: '412.5134', projected_net_profit: '-33.7859', roi_real: '1.71', roi_breakeven: '1.62', projected_roi_real: '1.46', projected_roi_breakeven: '1.67', ad_system_breakeven_roi: '2.86', ad_system_breakeven_roi_status: 'estimated_known_costs' }, meta: {} }} />);
  const sales = screen.getByLabelText('销售'); const costs = screen.getByLabelText('成本'); const profit = screen.getByLabelText('利润');
  expect(within(sales).getByText('1,234.57')).toBeInTheDocument();
  expect(document.getElementById('kpi-effective-sales')).toHaveTextContent('661.98');
  expect(document.getElementById('kpi-spend')).toHaveTextContent('270.30');
  expect(document.getElementById('kpi-net-profit')).toHaveTextContent('14.64');
  expect(within(sales).queryByText('661.98')).toBeNull();
  expect(within(costs).queryByText('270.30')).toBeNull();
  expect(costs.querySelector('#sum-purchase-cost')).toHaveTextContent('—');
  expect(within(costs).getByText('未提供汇总；采购价为单件口径')).toBeInTheDocument();
  expect(profit.querySelector('#sum-net-revenue')).toHaveTextContent('—');
  expect(within(profit).getByText('未提供汇总；净利润为服务端结果')).toBeInTheDocument();
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：预计最终列随投影下线隐藏，原断言：
  // expect(within(profit).getByText('412.51')).toBeInTheDocument();
  // expect(within(profit).getByText('-33.79')).toBeInTheDocument();
  expect(within(profit).queryByText('412.51')).toBeNull();
  expect(within(profit).queryByText('-33.79')).toBeNull();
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

it('separates the reporting dates from the server sample and keeps the sample inside profit', () => {
  const data = { items: [], total: 0, totals: {}, meta: { projection: { calculated_at: '2026-11-25T18:00:00Z', sample_start: '2026-10-20', sample_end: '2026-11-18', lookback_days: 30, maturity_lag_days: 7 } } };
  const view = render(<Summary data={data} scope="2026-11-19 ~ 2026-11-25" projectionControl={<button>TEST 样本切换</button>} />);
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
  expect(within(costs).getByText('其中：全损成本')).toBeInTheDocument();
  expect(costs.querySelector('#sum-full-loss-cost')).toHaveTextContent('200.00');
  expect(document.getElementById('sum-net-revenue')).toHaveTextContent('3,000.00');
  expect(document.getElementById('sum-net-profit')).toHaveTextContent('840.00');
  expect(within(costs).queryByText(/未提供汇总/)).toBeNull();
  view.rerender(<Summary data={{ items: [], total: 0, totals: { cogs_total: '0.0000', strict_full_loss_cost: '0.0000', net_revenue: '0.0000' }, meta: {} }} />);
  expect(costs.querySelector('#sum-purchase-cost')).toHaveTextContent('0.00');
  expect(document.getElementById('sum-net-revenue')).toHaveTextContent('0.00');
});

it('keeps the server default-cost warning out of the cost card', () => {
  render(<Summary data={{ items: [], total: 1, totals: { cogs_total: '40.0000' }, meta: { warnings: ['default_unit_cost_used'], presentation: { default_cost_alert_message: 'TEST 缺价按后端默认单价估算' } } }} />);
  expect(within(screen.getByLabelText('成本')).queryByText(/采购成本含估算/)).toBeNull();
});

it('pulls net revenue and net profit into a prominent headline and colors profit versus loss', () => {
  render(<Summary data={{ items: [], total: 0, totals: { net_revenue: '661.9793', net_profit: '14.6395', profit_status: 'profit', projected_net_revenue: '412.5134', projected_net_profit: '33.7859', roi_real: '1.71', roi_breakeven: '1.62' }, meta: {} }} />);
  const profit = screen.getByLabelText('利润');
  const roi = within(profit).getByRole('group', { name: 'ROI对照' });
  expect(profit.querySelector('#sum-net-profit')).toHaveTextContent('14.64');
  expect(profit.querySelector('#sum-net-profit')).toHaveClass('text-accent');
  expect(profit.querySelector('#sum-net-revenue')).toHaveTextContent('661.98');
  expect(profit.querySelector('#sum-net-revenue')).not.toHaveClass('text-accent');
  expect(profit.querySelector('#sum-net-revenue')).not.toHaveClass('text-danger');
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：预计净利润/预计净收入元素随投影下线隐藏，原断言：
  // expect(profit.querySelector('#sum-projected-net-profit')).toHaveTextContent('33.79');
  // expect(profit.querySelector('#sum-projected-net-profit')).toHaveClass('text-accent');
  // expect(profit.querySelector('#sum-projected-net-revenue')).toHaveTextContent('412.51');
  // expect(profit.querySelector('#sum-projected-net-revenue')).not.toHaveClass('text-accent');
  // expect(profit.querySelector('#sum-projected-net-revenue')).not.toHaveClass('text-danger');
  expect(profit.querySelector('#sum-projected-net-profit')).toBeNull();
  expect(profit.querySelector('#sum-projected-net-revenue')).toBeNull();
  expect(roi).not.toContainElement(profit.querySelector('#sum-net-profit'));
  expect(roi).not.toContainElement(profit.querySelector('#sum-net-revenue'));
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：原断言（querySelector 现返回 null，改为注释）：
  // expect(roi).not.toContainElement(profit.querySelector('#sum-projected-net-profit'));
  // expect(roi).not.toContainElement(profit.querySelector('#sum-projected-net-revenue'));
  expect(profit.querySelector('#sum-roi')).toHaveTextContent('1.71');
  expect(profit.querySelector('#sum-roi')).toHaveClass('text-accent');
  expect(within(profit).queryByRole('grid', { name: '当前与预计最终对比' })).toBeNull();
  expect(within(profit).queryByText('盈利')).toBeNull();
  expect(profit.querySelector('.erp-overview-comparison')).not.toBeNull();
  expect(profit.querySelector('.erp-overview-primary #sum-net-profit')).not.toBeNull();
});

it('colors losses in danger and does not treat missing or zero projected profit as a loss', () => {
  const view = render(<Summary data={{ items: [], total: 0, totals: { net_revenue: '-12.3456', net_profit: '-10.5000', profit_status: 'loss', projected_net_revenue: '-4.0000', projected_net_profit: '-33.7859' }, meta: {} }} />);
  const profit = screen.getByLabelText('利润');
  expect(profit.querySelector('#sum-net-profit')).toHaveClass('text-danger');
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：预计净利润/预计净收入元素随投影下线隐藏，原断言：
  // expect(profit.querySelector('#sum-projected-net-profit')).toHaveClass('text-danger');
  // expect(profit.querySelector('#sum-projected-net-revenue')).toHaveClass('text-danger');
  expect(profit.querySelector('#sum-projected-net-profit')).toBeNull();
  expect(profit.querySelector('#sum-projected-net-revenue')).toBeNull();
  expect(within(profit).queryByText('亏损')).toBeNull();
  view.rerender(<Summary data={{ items: [], total: 0, totals: { net_profit: '0.0000', profit_status: 'break_even', projected_net_profit: '', projected_net_revenue: '-0.0000' }, meta: {} }} />);
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：原断言（元素已不渲染）：
  // expect(document.getElementById('sum-projected-net-profit')).toHaveTextContent('—');
  // expect(document.getElementById('sum-projected-net-profit')).not.toHaveClass('text-danger');
  // expect(document.getElementById('sum-projected-net-profit')).not.toHaveClass('text-accent');
  // expect(document.getElementById('sum-projected-net-revenue')).toHaveTextContent('0.00');
  // expect(document.getElementById('sum-projected-net-revenue')).not.toHaveClass('text-danger');
  expect(document.getElementById('sum-projected-net-profit')).toBeNull();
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

it('shows model profit once and explains the allocation without changing either revenue or ROI', async () => {
  const totals = {
    net_profit: '-187.4500', profit_status: 'loss', projected_net_profit: '-187.4500',
    net_revenue: '320.00', projected_net_revenue: '344.00', roi_real: '2.20',
  };
  const meta = { presentation: { summary_hints: { net_profit: 'TEST 旧口径', projected_net_profit: 'TEST 旧预测' } } };
  render(<Summary modelProfit data={{ items: [], total: 1, totals, meta }} />);
  expect(screen.getAllByText('-187.45')).toHaveLength(1);
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：历史预测依据卡整体隐藏，原断言：
  // expect(screen.getByRole('region', { name: '历史预测依据' })).toHaveTextContent(/回看天数仅用于预计净收入、全损.*越南昨日正式 V15/);
  expect(screen.queryByRole('region', { name: '历史预测依据' })).toBeNull();
  expect(document.getElementById('kpi-net-profit')).toHaveClass('text-danger');
  expect(screen.queryByText('预计净利润')).toBeNull();
  expect(document.getElementById('sum-net-revenue')).toHaveTextContent('320.00');
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：预计净收入元素随投影下线隐藏，原断言：
  // expect(document.getElementById('sum-projected-net-revenue')).toHaveTextContent('344.00');
  expect(document.getElementById('sum-projected-net-revenue')).toBeNull();
  expect(document.getElementById('sum-roi')).toHaveTextContent('2.20');
  await userEvent.click(screen.getByRole('button', { name: '查看预测净利润 · V15口径' }));
  const dialog = await screen.findByRole('dialog');
  expect(dialog).toHaveTextContent(/订单创建日.*已结算.*未结清.*越南昨日正式 V15 客观预测.*销售额占比分摊.*销售额缺失或为零时按件数分摊.*广告费只扣一次.*—/);
  expect(dialog).not.toHaveTextContent('TEST 旧口径');
});

it('displays V15 coverage and labels partial profit using the whole selection, even on an empty page', () => {
  const totals = { net_profit: '-9.00', forecast_quality: { total_count: 10, covered_count: 7, estimated_count: 2, missing_count: 1, coverage_rate: '0.7000' } };
  render(<Summary modelProfit data={{ items: [], total: 4, totals, meta: {} }} />);
  expect(document.getElementById('kpi-net-profit')).toHaveTextContent('-9.00');
  expect(screen.getByText(/预测净利润 · 覆盖 70.00%（7\/10 单，含取消）/)).toBeVisible();
  expect(screen.getByText('补估 2 单')).toBeVisible();
  expect(screen.getByText('部分汇总 · 1 单未计入')).toBeVisible();
});

it('never fills unavailable V15 profit with a projection or a sum of visible rows', () => {
  const items = [{ spu_pk: '1', spu_id: 'TEST_SPU', title: null, status: null, main_image_url: null, net_profit: '29.50' }];
  const totals = { net_profit: null, projected_net_profit: '24.00', profit_status: 'unavailable' };
  render(<Summary modelProfit data={{ items, total: 4, totals, meta: {} }} />);
  expect(document.getElementById('kpi-net-profit')).toHaveTextContent('—');
  expect(document.getElementById('kpi-net-profit')).not.toHaveClass('text-danger');
  expect(screen.queryByText('24.00')).toBeNull();
  expect(screen.queryByText('29.50')).toBeNull();
});

import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import Finance from './index';

const { reads, fixtures } = vi.hoisted(() => ({
  reads: vi.fn(),
  fixtures: { rows: false, verified: true },
}));
vi.mock('./api', async (load) => ({
  ...(await load<typeof import('./api')>()),
  useFinance: (_: string, tab: string, query: Record<string, string> | null, revision?: number) => {
    reads({ tab, query, revision });
    if (!query) return {};
    if (tab === 'bootstrap') return { data: {
      shops: [{ shopPk: '1', label: 'TEST_shop' }], currencies: ['VND'],
      today: '2026-12-15', asOf: '2026-12-15T00:00:00Z',
    } };
    const meta = { missingRates: [], bills: 1, verifiedBills: tab === 'statements' ? 0 : 1 };
    if (tab === 'overview') return { data: { meta, totals: null, days: [] } };
    if (fixtures.rows) {
      const shop = { shopPk: '1', label: 'TEST_shop' };
      const payout = {
        shop, payoutId: 'TEST_PAY_A', paidAt: '2026-12-15T00:00:00Z', status: 'PAID', rawStatus: 'PAID',
        amount: '300.0000', currency: 'VND', settlementAmount: '300.0000', settlementCurrency: 'VND',
        billCount: 2, openBills: 0, billNet: '300.0000', delta: '0.0000', check: 'MATCH', revision: 1,
      };
      const statement = {
        shop, statementId: 'TEST_BILL_A', aliasId: null, statementTime: '2026-12-15T00:00:00Z',
        currency: 'VND', net: '100.0000', status: 'PAID', rawStatus: 'PAID', link: 'LINKED',
        payoutId: 'TEST_PAY_A', check: fixtures.verified ? 'MATCH' : 'UNVERIFIED', verified: fixtures.verified,
        delta: '0.0000', formulaDelta: '0.0000', formulaIssues: fixtures.verified ? 0 : null, revision: 1,
      };
      if (tab === 'payouts') return { data: { meta, items: [payout], total: 2, nextCursor: query.cursor ? null : 'next' } };
      if (tab === 'statements') return { data: { meta, items: [statement], total: 2, nextCursor: query.cursor ? null : 'next' } };
      if (tab === 'payout') return { data: {
        meta, item: payout,
        info: { beforeExchangeAmount: null, beforeExchangeCurrency: null, reserveAmount: null, reserveCurrency: null, exchangeRate: null },
        items: [statement], total: 1, nextCursor: null,
      } };
      if (tab === 'statement') return { data: {
        meta, item: statement, revenue: '100.0000', fee: '0.0000', adjustment: '0.0000', paymentTime: null,
        detailNet: fixtures.verified ? '100.0000' : null, detailCount: fixtures.verified ? 1 : null,
        items: [], total: fixtures.verified ? 0 : null, nextCursor: null,
      } };
      if (tab === 'components') return { data: {
        meta, totals: [], total: 1, nextCursor: null,
        items: [{ code: 'SETTLEMENT', label: '结算净额', category: '结算', role: 'NET', currency: 'VND',
          paid: '100.0000', processing: null, other: null, presentCount: 1, nonzeroCount: 1 }],
      } };
    }
    return { data: { meta, items: [], total: query.check ? 0 : 2, nextCursor: query.cursor ? null : 'next' } };
  },
}));

beforeEach(() => {
  reads.mockClear();
  fixtures.rows = false;
  fixtures.verified = true;
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(new Date('2026-12-15T06:00:00Z'));
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it('groups finance metadata into a hoverable explanation instead of inline clutter', async () => {
  render(<Finance {...({ bootstrap: { rootPath: '' } } as PageProps)} />);
  expect(screen.queryByRole('navigation', { name: '当前财务范围' })).toBeNull();
  expect(screen.queryByText('汇率与币种')).toBeNull();
  const user = userEvent.setup({ delay: null });
  await user.hover(document.body);
  await user.hover(screen.getByRole('button', { name: '数据说明' }));
  const tooltip = await screen.findByRole('tooltip');
  expect(tooltip).toHaveTextContent('汇率与币种');
  expect(tooltip).toHaveTextContent('人民币 CNY');
  expect(tooltip).toHaveTextContent('查询范围');
  expect(tooltip).toHaveTextContent('当前范围：全部数据');
  expect(tooltip).toHaveTextContent('数据覆盖');
  expect(tooltip).toHaveTextContent('数据截点');
});

it('preserves the active tab and avoids redundant navigation for empty and pending results', () => {
  const props = { bootstrap: { rootPath: '' } } as PageProps;
  render(<Finance {...props} />);
  const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
  expect(screen.queryByText('查看待核验')).toBeNull();
  click('账单');
  fireEvent.change(screen.getByLabelText('列表检索'), { target: { value: 'TEST_1' } });
  click('搜索');
  click('下一页');
  click('账单');
  expect(screen.getByDisplayValue('TEST_1')).toBeTruthy();
  expect(screen.getByText(/第 2 页/)).toBeTruthy();
  click('数据说明');
  click('查看待核验');
  expect(screen.queryByText('查看待核验')).toBeNull();
  expect(screen.queryByText('下一页')).toBeNull();
});

it('removes header lookup and refresh controls and re-reads unchanged filters on every query', () => {
  const props = { bootstrap: { rootPath: '' } } as PageProps;
  render(<Finance {...props} />);
  expect(screen.queryByLabelText('跨日期查单')).toBeNull();
  expect(screen.queryByRole('button', { name: '查单' })).toBeNull();
  expect(screen.queryByRole('button', { name: '刷新' })).toBeNull();
  const revisions = () => reads.mock.calls.filter(([call]) => call.tab === 'overview').map(([call]) => call.revision);
  expect(revisions()).toEqual([0]);
  fireEvent.click(screen.getByRole('button', { name: '查询' }));
  expect(revisions()).toEqual([0, 1]);
  fireEvent.click(screen.getByRole('button', { name: '查询' }));
  expect(revisions()).toEqual([0, 1, 2]);
});

it('applies shortcut dates immediately, re-reads on repeat, and keeps all_time for all dates', () => {
  const props = { bootstrap: { rootPath: '' } } as PageProps;
  render(<Finance {...props} />);
  const calls = () => reads.mock.calls.filter(([call]) => call.tab === 'overview').map(([call]) => call);
  const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
  expect(calls().at(-1)).toMatchObject({
    query: { start: '2026-12-09', end: '2026-12-15', all_time: '' },
    revision: 0,
  });
  click('昨日');
  expect(calls().at(-1)).toMatchObject({
    query: { start: '2026-12-14', end: '2026-12-14', all_time: '' },
    revision: 1,
  });
  expect(screen.getByLabelText('开始日期')).toHaveValue('2026-12-14');
  expect(screen.getByLabelText('结束日期')).toHaveValue('2026-12-14');
  expect(screen.queryByText('筛选未应用')).toBeNull();
  const count = calls().length;
  click('昨日');
  expect(calls()).toHaveLength(count + 1);
  expect(calls().at(-1)).toMatchObject({ revision: 2 });
  click('近7天');
  expect(calls().at(-1)).toMatchObject({
    query: { start: '2026-12-09', end: '2026-12-15' },
    revision: 3,
  });
  expect(screen.queryByText('筛选未应用')).toBeNull();
  click('近30天');
  expect(calls().at(-1)).toMatchObject({
    query: { start: '2026-11-16', end: '2026-12-15' },
    revision: 4,
  });
  click('本月');
  expect(calls().at(-1)).toMatchObject({
    query: { start: '2026-12-01', end: '2026-12-15' },
    revision: 5,
  });
  click('上月');
  expect(calls().at(-1)).toMatchObject({
    query: { start: '2026-11-01', end: '2026-11-30' },
    revision: 6,
  });
  expect(screen.queryByText('筛选未应用')).toBeNull();
  click('全部');
  expect(calls().at(-1)).toMatchObject({
    query: { start: '', end: '', all_time: 'true' },
    revision: 7,
  });
  expect(screen.getByLabelText('开始日期')).toHaveValue('');
  expect(screen.getByLabelText('结束日期')).toHaveValue('');
  expect(screen.queryByText('筛选未应用')).toBeNull();
});

it('shortcut dates reset the cursor, keep applied filters, and leave other draft fields untouched', () => {
  const props = { bootstrap: { rootPath: '' } } as PageProps;
  render(<Finance {...props} />);
  const readings = () => reads.mock.calls.map(([call]) => call).filter((call) => call.tab === 'statements');
  const last = () => readings().at(-1);
  const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
  const shopValue = () => document.querySelector('.select__value')?.textContent;
  const pickShop = (value: string) => {
    const select = document.querySelector('[data-testid="hidden-select-container"] select')!;
    fireEvent.change(select, { target: { value } });
  };
  click('账单');
  fireEvent.change(screen.getByLabelText('列表检索'), { target: { value: 'TEST_1' } });
  click('搜索');
  expect(last()).toMatchObject({ query: { q: 'TEST_1' } });
  click('下一页');
  expect(last()).toMatchObject({ query: { cursor: 'next' } });
  expect(screen.getByText(/第 2 页/)).toBeTruthy();
  pickShop('1');
  click('昨日');
  expect(last()).toMatchObject({
    query: {
      q: 'TEST_1',
      start: '2026-12-14',
      end: '2026-12-14',
      shop_pk: '',
      cursor: '',
    },
  });
  expect(screen.getByText(/第 1 页/)).toBeTruthy();
  expect(shopValue()).toBe('TEST_shop');
  expect(screen.queryByText('筛选未应用')).toBeTruthy();
  click('查询');
  expect(last()).toMatchObject({ query: { shop_pk: '1', q: 'TEST_1' } });
  expect(screen.queryByText('筛选未应用')).toBeNull();
  pickShop('__all');
  click('近7天');
  expect(last()).toMatchObject({
    query: {
      shop_pk: '1',
      q: 'TEST_1',
      start: '2026-12-09',
      end: '2026-12-15',
      cursor: '',
    },
  });
  expect(shopValue()).toBe('全部店铺');
  expect(screen.getByText('筛选未应用')).toBeTruthy();
});

it('free date fields still require the query submit to apply', () => {
  const props = { bootstrap: { rootPath: '' } } as PageProps;
  render(<Finance {...props} />);
  const calls = () => reads.mock.calls.filter(([call]) => call.tab === 'overview').map(([call]) => call);
  fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-11-05' } });
  fireEvent.change(screen.getByLabelText('结束日期'), { target: { value: '2026-11-10' } });
  expect(screen.getByText('筛选未应用')).toBeTruthy();
  expect(calls().at(-1)).toMatchObject({
    query: { start: '2026-12-09', end: '2026-12-15' },
    revision: 0,
  });
  fireEvent.click(screen.getByRole('button', { name: '查询' }));
  expect(calls().at(-1)?.query).toMatchObject({ start: '2026-11-05', end: '2026-11-10' });
  expect(calls().at(-1)?.revision).toBe(1);
  expect(screen.queryByText('筛选未应用')).toBeNull();
});

it('recalculates rolling shortcuts from the current Vietnam day after midnight', () => {
  const props = { bootstrap: { rootPath: '' } } as PageProps;
  render(<Finance {...props} />);
  const calls = () => reads.mock.calls.filter(([call]) => call.tab === 'overview').map(([call]) => call);
  vi.setSystemTime(new Date('2026-12-15T17:00:00Z'));
  fireEvent.click(screen.getByRole('button', { name: '近7天' }));
  expect(calls().at(-1)?.query).toMatchObject({ start: '2026-12-10', end: '2026-12-16' });
  expect(screen.getByLabelText('结束日期')).toHaveValue('2026-12-16');
});

it('enters a payout scope, preserves it across views, and exits with reset pagination', () => {
  fixtures.rows = true;
  render(<Finance {...({ bootstrap: { rootPath: '' } } as PageProps)} />);
  const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
  const last = (tab: string) => reads.mock.calls.map(([call]) => call).filter((call) => call.tab === tab).at(-1);
  const expectScope = (text: string) => {
    click('数据说明');
    expect(screen.getByRole('dialog')).toHaveTextContent(text);
    click('关闭数据说明');
  };
  click('打款');
  click('2 张账单');
  expect(last('statements')?.query).toMatchObject({ payout_id: 'TEST_PAY_A', shop_pk: '1', currency: 'VND' });
  expectScope('打款 TEST_PAY_A');
  expect(screen.getByLabelText('店铺')).toBeDisabled();
  click('交易流水');
  expect(last('transactions')?.query).toMatchObject({ payout_id: 'TEST_PAY_A' });
  click('费用分析');
  expect(last('components')?.query).toMatchObject({ payout_id: 'TEST_PAY_A' });
  click('账单');
  click('下一页');
  expect(last('statements')?.query).toMatchObject({ cursor: 'next', payout_id: 'TEST_PAY_A' });
  click('查看全部');
  expect(last('statements')?.query).toMatchObject({ cursor: '' });
  expect(last('statements')?.query.payout_id).toBeUndefined();
  expectScope('全部数据');
});

it('uses canonical statement scope for detail views and component drilldown', () => {
  fixtures.rows = true;
  render(<Finance {...({ bootstrap: { rootPath: '' } } as PageProps)} />);
  const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
  const last = (tab: string) => reads.mock.calls.map(([call]) => call).filter((call) => call.tab === tab).at(-1);
  const expectScope = (text: string) => {
    click('数据说明');
    expect(screen.getByRole('dialog')).toHaveTextContent(text);
    click('关闭数据说明');
  };
  click('打款');
  click('TEST_PAY_A');
  click('查看全部关联账单');
  click('TEST_BILL_A');
  click('查看费用分析');
  expect(last('components')?.query).toMatchObject({ statement_id: 'TEST_BILL_A', shop_pk: '1' });
  expect(last('components')?.query.payout_id).toBeUndefined();
  expectScope('打款 TEST_PAY_A');
  expectScope('账单 TEST_BILL_A');
  click('订单结算');
  expect(last('orders')?.query).toMatchObject({ statement_id: 'TEST_BILL_A' });
  click('费用分析');
  click('¥100.00');
  expect(last('transactions')?.query).toMatchObject({
    statement_id: 'TEST_BILL_A', component_code: 'SETTLEMENT', status: 'PAID', sort: 'selectedAmount',
  });
});

it('restores the previous unscoped screen with browser history', () => {
  vi.stubGlobal('scrollTo', vi.fn());
  fixtures.rows = true;
  render(<Finance {...({ bootstrap: { rootPath: '' } } as PageProps)} />);
  const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
  click('打款');
  click('2 张账单');
  fireEvent.popState(window, new PopStateEvent('popstate', { state: { financePast: 0 } }));
  const payouts = reads.mock.calls.map(([call]) => call).filter((call) => call.tab === 'payouts');
  expect(payouts.at(-1)?.query.payout_id).toBeUndefined();
  click('数据说明');
  expect(screen.getByRole('dialog')).toHaveTextContent('全部数据');
});

it('disables statement detail navigation while statement details are unverified', () => {
  fixtures.rows = true;
  fixtures.verified = false;
  render(<Finance {...({ bootstrap: { rootPath: '' } } as PageProps)} />);
  const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
  click('打款');
  click('2 张账单');
  click('TEST_BILL_A');
  expect(screen.getByRole('button', { name: '查看交易' })).toBeDisabled();
  expect(screen.getByRole('button', { name: '查看订单结算' })).toBeDisabled();
  expect(screen.getByRole('button', { name: '查看费用分析' })).toBeDisabled();
});

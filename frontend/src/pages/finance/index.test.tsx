import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import Finance from './index';

const { reads } = vi.hoisted(() => ({ reads: vi.fn() }));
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
    return { data: { meta, items: [], total: query.check ? 0 : 2, nextCursor: query.cursor ? null : 'next' } };
  },
}));

beforeEach(() => {
  reads.mockClear();
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(new Date('2026-12-15T06:00:00Z'));
});
afterEach(() => vi.useRealTimers());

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

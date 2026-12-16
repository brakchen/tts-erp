import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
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

beforeEach(() => reads.mockClear());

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

it('keeps shortcut dates in the draft until query applies them', () => {
  const props = { bootstrap: { rootPath: '' } } as PageProps;
  render(<Finance {...props} />);
  const ranges = () => reads.mock.calls.filter(([call]) => call.tab === 'overview').map(([call]) => call.query);
  const initialRange = ranges().at(-1);
  fireEvent.click(screen.getByRole('button', { name: '昨日' }));
  expect(screen.getByLabelText('开始日期')).toHaveValue('2026-12-14');
  expect(screen.getByLabelText('结束日期')).toHaveValue('2026-12-14');
  expect(ranges().at(-1)).toEqual(initialRange);
  expect(screen.getByText('筛选未应用')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '查询' }));
  expect(ranges().at(-1)).toMatchObject({ start: '2026-12-14', end: '2026-12-14' });
});

import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import Finance from './index';

vi.mock('./api', async (load) => ({
  ...(await load<typeof import('./api')>()),
  useFinance: (_: string, tab: string, query: Record<string, string> | null) => {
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

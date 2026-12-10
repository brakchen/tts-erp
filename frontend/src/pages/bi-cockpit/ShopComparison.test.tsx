import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { toastQueue } from '@heroui/react';
import ShopComparison from './ShopComparison';
import type { ComparisonRow, Values } from './comparison';

vi.mock('./ComparisonCharts', () => ({ default: ({ row, metric }: { row: ComparisonRow; metric: string }) =>
  <output>{row.name + '/' + metric}</output> }));
afterEach(() => { toastQueue.clear(); vi.unstubAllGlobals(); });
it('keeps stores visible while switching the selected metric, shop and comparison period', async () => {
  const current: Values = { gmv: '100', orders: '5', adRoi: '3', breakeven: null, ads: '10',
    procurement: '40', cost: '50', profit: '-5', forecast: null };
  const base = { current, previous: { ...current, gmv: '75' }, defaultPriceLines: 0, previousDefaultPriceLines: 1,
    missingSales: 0, previousMissingSales: 0, unlinkedLines: 0, previousUnlinkedLines: 0, days: [], previousDays: [] };
  const fetchMock = vi.fn(async (_url: string) => new Response(JSON.stringify({ rangeLabel: 'TEST 范围', defaultPurchaseUnitCost: '40', rows: [
    { ...base, name: '全部店铺', shopPk: null }, { ...base, name: '3店-TEST', shopPk: 7 },
  ] })));
  vi.stubGlobal('fetch', fetchMock);
  render(<ShopComparison rootPath="/tts" />);
  await screen.findByRole('rowheader', { name: '全部店铺' });
  expect(screen.queryByText(/TEST 范围|金额单位/)).not.toBeInTheDocument();
  expect(screen.getByText(/上期 1 条明细按 40 元\/件估算采购成本/)).toBeVisible();
  expect(screen.getByRole('button', { name: '全部店铺 采购成本' })).toHaveTextContent('40');
  fireEvent.click(screen.getByRole('button', { name: '3店-TEST GMV' }));
  expect(screen.getByText('3店-TEST/gmv')).toBeVisible();
  expect(screen.getAllByText('+25')).toHaveLength(2);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: '全部时间' }));
  await waitFor(() => expect(fetchMock.mock.calls.at(-1)?.[0]).toContain('period=all'));
  expect(screen.queryByText('+25')).toBeNull();
});

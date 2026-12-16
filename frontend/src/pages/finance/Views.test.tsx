import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { dateTime, day } from './api';
import type { Trend } from './contracts';
import { DailyTrend, Grid } from './Views';

it('shows payout seconds in Vietnam time and keeps daily dates separate', () => {
  const paidAt = '2026-12-15T17:03:09Z';
  expect(dateTime(paidAt)).toBe('2026-12-16 00:03:09');
  expect(day(paidAt)).toBe('2026-12-16');
  expect(dateTime(null)).toBe('—');
});

it('switches payout sort fields and restores default ordering', () => {
  const update = vi.fn();
  const table = (query: Record<string, string>) => (
    <Grid titles="打款号|差额" rows={ [['TEST_1', '0']] } sorting={{ query, update }} />
  );
  const { rerender } = render(table({}));
  for (const [sort, direction] of [['absDelta', 'desc'], ['absDelta', 'asc'], ['', '']]) {
    fireEvent.click(screen.getByRole('button', { name: /^绝对差额/ }));
    expect(update).toHaveBeenLastCalledWith({ sort, direction });
    rerender(table({ sort, direction }));
  }
  fireEvent.click(screen.getByRole('button', { name: /^差额/ }));
  expect(update).toHaveBeenLastCalledWith({ sort: 'delta', direction: 'desc' });
});

it('fits all recorded days for both metrics and opens the correct date', () => {
  const go = vi.fn();
  const records = Array.from({ length: 10 }, (_, i) => ({
    day: '2026-12-' + (10 + i),
    totals: { paidCount: i ? 1 : 0, paidAmount: i ? '12' : null, billCount: 1, billedAmount: '9' },
  })) as Trend[];
  records[2].totals.paidAmount = null;
  const { rerender, container } = render(<DailyTrend records={records} all go={go} />);
  expect(container.querySelectorAll('.fc-compact button')).toHaveLength(19);
  expect(screen.getByRole('button', { name: /2026-12-12.*金额暂不可用/ })).toBeTruthy();
  expect(screen.getByText('26-12-10')).toBeTruthy();
  expect(screen.getByText('26-12-19')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: /2026-12-19.*平台已打款/ }));
  expect(go).toHaveBeenCalledWith('payouts', expect.anything(), { start: '2026-12-19', end: '2026-12-19' });
  fireEvent.click(screen.getByRole('button', { name: /2026-12-10.*账单结算额/ }));
  expect(go).toHaveBeenCalledWith('statements', {}, { start: '2026-12-10', end: '2026-12-10' });
  records[1].totals.billedAmount = '-6';
  rerender(<DailyTrend records={records} all={false} go={go} />);
  const bar = screen.getByRole('button', { name: /2026-12-11.*账单结算额/ }).querySelector('i')!;
  expect(bar.style.height).toBe('37px');
  expect(bar.style.top).toBe('50%');
});

import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { Grid } from './Views';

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

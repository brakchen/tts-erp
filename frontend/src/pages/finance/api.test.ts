import { describe, expect, it } from 'vitest';
import { amount, path, shift, valid } from './api';
import { paid, mismatch } from './Views';

describe('finance screens', () => {
  it('keeps identifiers and decimals exact', () => {
    expect(amount('-90071992547409931.3400')).toBe('¥-90,071,992,547,409,931.34');
    expect(amount('0.0000')).toBe('¥0.00');
    expect(amount('0.0003')).toBe('¥0.0003');
    expect(valid('Currency', '{')).toBe(false);
    expect(valid('CNY', 'VND')).toBe(false);
    expect(amount(null)).toBe('—');
    expect(valid('Money', 0)).toBe(false);
    expect(valid('Shop', { shopPk: 8, label: 'TEST' })).toBe(false);
    expect(valid('Shop', { shopPk: '8', label: 'TEST' })).toBe(true);
  });
  it('preserves search strings and excludes empty filters', () => {
    expect(path('lookup', { shop_pk: '', q: '0012+345' })).toBe('/v2/finance/lookup?q=0012%2B345');
    expect(path('payouts', paid)).toContain('currency_basis=PAYMENT&status=PAID');
    expect(path('payouts', mismatch)).toContain('check=AMOUNT_MISMATCH&currency_basis=SETTLEMENT');
  });
  it('uses completed calendar days', () => {
    expect(shift('2026-12-15', -7)).toBe('2026-12-08');
    expect(shift('2024-03-01', -1)).toBe('2024-02-29');
  });
});

import { act, renderHook, waitFor } from '@testing-library/react';
import { vi } from 'vitest';
import { useFinance } from './api';
import * as client from '../../shared/api/client';

it('clears the old scope immediately and ignores a late response', async () => {
  const pending: Array<(data: unknown) => void> = [];
  const spy = vi.spyOn(client, 'requestJson').mockImplementation(
    () =>
      new Promise((resolve) => {
        pending.push((data) => resolve({ data, status: 200, headers: new Headers() }));
      }),
  );
  const sample = (id: string) => ({
    shops: [{ shopPk: id, label: 'TEST' }],
    currencies: ['USD'],
    fxSnapshotId: '1',
    asOf: '2026-12-15T00:00:00Z',
    today: '2026-12-15',
    latestBillDay: null,
    coverage: 'OBSERVED',
  });
  try {
    const { result, rerender } = renderHook((rev: number) => useFinance('/tts', 'bootstrap', {}, rev), {
      initialProps: 0,
    });
    await act(async () => pending[0](sample('1')));
    expect(result.current.data?.shops[0].shopPk).toBe('1');
    rerender(1);
    expect(result.current.data).toBeUndefined();
    rerender(2);
    await act(async () => pending[2](sample('3')));
    await act(async () => pending[1](sample('2')));
    await waitFor(() => expect(result.current.data?.shops[0].shopPk).toBe('3'));
  } finally {
    spy.mockRestore();
  }
});

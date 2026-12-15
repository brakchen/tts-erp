import { describe, expect, it } from 'vitest';
import { amount, path, shift, valid } from './api';
import { paid, mismatch } from './Views';

describe('finance screens', () => {
  it('keeps identifiers and decimals exact', () => {
    expect(amount('-90071992547409931.3400')).toBe('-90,071,992,547,409,931.34');
    expect(amount('0.0000')).toBe('0');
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

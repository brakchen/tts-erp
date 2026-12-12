import { expect, it } from 'vitest';
import { decodeListing, decodeModelOverview } from './contracts';

it('decodes a table response without dashboard totals and preserves long identities', () => {
  const data = decodeListing({ items: [{ spu_pk: '90071992547409931', spu_id: 'TEST_LONG', spend: '1.2000' }], total: 1, meta: { fx: { as_of_at: '2026-12-10T00:00:00Z' } } });
  expect(data.items[0]).toMatchObject({ spu_pk: '90071992547409931', spend: '1.2000' });
  expect(data.totals).toEqual({});
  expect(() => decodeListing({ items: [], meta: {} })).toThrow();
});

it('shows no model profit for a legacy response while preserving other SPU data', () => {
  const input = {
    meta: {}, total: 1, items: [{ spu_pk: '1', spu_id: 'TEST_SPU', net_profit: '9.90', profit_status: 'profit', spend: '1.00' }],
    totals: { net_profit: '9.90', projected_net_profit: '12.00', profit_status: 'profit', net_revenue: '32.00' },
  };
  const legacy = decodeModelOverview(input);
  expect(legacy.totals).toMatchObject({ net_profit: null, projected_net_profit: null, profit_status: 'unavailable', net_revenue: '32.00' });
  expect(legacy.items[0]).toMatchObject({ net_profit: null, profit_status: 'unavailable', spend: '1.00' });
  const current = decodeModelOverview({ ...input, meta: { profit_basis: 'model' } });
  expect(current.totals.net_profit).toBe('9.90');
  expect(current.items[0]).toMatchObject({ net_profit: '9.90', profit_status: 'profit' });
});

import { expect, it } from 'vitest';
import { decodeListing } from './contracts';

it('decodes a table response without dashboard totals and preserves long identities', () => {
  const data = decodeListing({ items: [{ spu_pk: '90071992547409931', spu_id: 'TEST_LONG', spend: '1.2000' }], total: 1, meta: { fx: { as_of_at: '2026-12-10T00:00:00Z' } } });
  expect(data.items[0]).toMatchObject({ spu_pk: '90071992547409931', spend: '1.2000' });
  expect(data.totals).toEqual({});
  expect(() => decodeListing({ items: [], meta: {} })).toThrow();
});

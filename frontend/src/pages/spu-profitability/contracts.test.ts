import { expect, it } from 'vitest';
import { decodeFocusedOverview, decodeListing, decodeModelOverview } from './contracts';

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

it('retains the server breakdown and distinguishes old sample-based revenue from V15 revenue', () => {
  const input = { meta: { profit_basis: 'model', window: { end: '2026-12-12' } }, total: 0, items: [] };
  const legacyTotals = { net_profit: '0.00', projected_net_profit: '0.00', projected_net_revenue: '777.00' };
  expect(decodeModelOverview({ ...input, totals: legacyTotals }).totals)
    .toMatchObject({ net_profit: '0.00', projected_net_revenue: null });
  const totals = { ...legacyTotals, current_net_profit: '-9.00', projected_cogs_total: '750.00', forecast_ad_spend: '27.00' };
  expect(decodeModelOverview({ ...input, totals }).totals).toEqual(totals);
  expect(decodeModelOverview({ ...input, totals, meta: {} }).totals).toMatchObject({
    current_net_profit: null, forecast_ad_spend: null, projected_cogs_total: null, projected_net_revenue: null,
  });
});

it('accepts only the focused model marker for projected profit on the overview and rows', () => {
  const quality = { total_count: 5, covered_count: 4, estimated_count: 1, missing_count: 0, coverage_rate: '0.8000' };
  const totals = { net_profit: '9.90', profit_status: 'profit', projected_net_profit: '-2.00', projected_net_revenue: '12.00',
    forecast_quality: quality, roi_real: '1.75' };
  const input = { items: [{ spu_pk: 1, spu_id: 'TEST_1', ...totals, projected_net_profit: '0.00' }], total: 1, totals };
  const meta = { profit_basis: 'model_projection' };
  const decoded = decodeFocusedOverview({ ...input, meta });
  expect(decoded.totals).toEqual(totals);
  expect(decoded.items[0]).toMatchObject({ projected_net_profit: '0.00', forecast_quality: quality, net_profit: '9.90' });
  for (const legacy of [{}, { profit_basis: 'model' }]) {
    const result = decodeFocusedOverview({ ...input, meta: legacy });
    for (const values of [result.totals, result.items[0]]) {
      expect(values).toMatchObject({ net_profit: '9.90', profit_status: 'profit', projected_net_profit: null,
        projected_net_revenue: '12.00', roi_real: '1.75' });
      expect(values.forecast_quality).toBeUndefined();
    }
  }
  const unavailable = decodeFocusedOverview({ ...input, meta, totals: { ...totals, projected_net_profit: null } });
  expect(unavailable.totals.projected_net_profit).toBeNull();
  expect(() => decodeFocusedOverview({ ...input, meta, totals: { ...totals, forecast_quality: { ...quality, missing_count: -1 } } })).toThrow();
});

it('rejects stale, legacy and wrong-scope reports before displaying totals', async () => {
  const { decodeReportV2 } = await import('./contracts');
  const expected = {kind: 'focused' as const, shopPk: '7', start: '2026-12-01', end: '2026-12-02'};
  const reportScope = {version: 2, kind: 'focused', shopPk: '7', focusedCount: 0, idleCount: 0, baseCount: 0, emptyFocus: true};
  const data = {items: [], total: 0, totals: {}, meta: {profit_basis:'model', reportScope, window:{start:expected.start, end:expected.end}}};
  expect(decodeReportV2(data, expected).total).toBe(0);
  for (const change of [{shopPk:'8'}, {kind:'shop'}, {version:1}, {focusedCount:1}]) {
    expect(() => decodeReportV2({...data, meta:{...data.meta, reportScope:{...reportScope,...change}}},expected)).toThrow();
  }
  expect(() => decodeReportV2(data, {...expected, end:'2026-12-03'})).toThrow();
});

import { expect, it } from 'vitest';
import { decodeReportV2 } from './contracts';
import { initialQuery, queryParams } from './query';

it('validates the shop, view, period and empty list before decoding model amounts', () => {
  const query = initialQuery('focused-spus', '?shop_pk=7&w_start=2026-12-15');
  const params = queryParams(query, true);
  expect(params.get('report_version')).toBe('2');
  const reportScope = { kind: 'focused', version: 2, shopPk: '7', focusedCount: 0, baseCount: 0, idleCount: 0, emptyFocus: true };
  const data = { items: [], total: 0, totals: {}, meta: { reportScope, profit_basis: 'model', window: { start: '2026-12-15', end: null } } };
  expect(decodeReportV2(data, params).total).toBe(0);
  for (const patch of [{kind: 'shop'}, {shopPk: '8'}, {version: 1}, {idleCount: 1}]) {
    expect(() => decodeReportV2({...data, meta: {...data.meta, reportScope: {...reportScope, ...patch}}}, params)).toThrow();
  }
  params.set('w_end', '2026-12-16');
  expect(() => decodeReportV2(data, params)).toThrow();
});

import { describe, expect, it } from 'vitest';
import { datePresets, initialQuery, queryParams, preferenceKey, persistQuery, readPreferences, reportingDate, parseIds } from './query';

describe('profitability page scope', () => {
  it('restores effective order rate sorting and sends it to the backend', () => {
    const q = initialQuery('spu-roi', '', { sort: 'effective_order_rate', order: 'desc' });
    expect(q.sort).toBe('effective_order_rate');
    expect(queryParams(q, false).get('sort')).toBe('effective_order_rate');
    expect(queryParams(q, false).get('order')).toBe('desc');
  });
  it('keeps explicit drill dates and exact business identities ahead of saved preferences', () => {
    const q = initialQuery('spu-roi', '?shop_pk=7&spu_ids=90071992547409931&w_start=2026-09-24&w_end=2026-09-30', { shopPk: '8', datesTouched: true, wStart: '2026-01-01', wEnd: '2026-02-01' });
    expect(q).toMatchObject({ shopPk: '7', spuIds: ['90071992547409931'], wStart: '2026-09-24', wEnd: '2026-09-30', datesTouched: true });
    expect(queryParams(q, false).get('spu_ids')).toBe('90071992547409931');
  });
  it('preserves invalid URL dates for server validation instead of widening the window', () => {
    const q = initialQuery('spu-roi', '?shop_pk=7&w_start=invalid&w_end=2026-09-30');
    expect(queryParams(q, false).get('w_start')).toBe('invalid');
  });
  it('keeps focused and exact selection separate and each profile preferences independent', () => {
    const q = initialQuery('focused-spus', '?shop_pk=7');
    expect(q.wStart).toBe('');
    expect(queryParams(q, true).get('scope')).toBe('focused');
    expect(queryParams(q, true).has('spu_ids')).toBe(false);
    expect(preferenceKey('focused-spus')).not.toBe(preferenceKey('spu-roi'));
  });
  it.each(['spu-roi', 'focused-spus'] as const)('ignores retired preferences and omits retired filters for %s', (profile) => {
    const q = initialQuery(profile, '?shop_pk=7', { includeAll: true, feePercent: '99' });
    const params = queryParams(q, profile === 'focused-spus');
    expect(params.has('include_all')).toBe(false);
    expect(params.has('fee_rate')).toBe(false);
    persistQuery(profile, q);
    expect(readPreferences(profile)).not.toHaveProperty('includeAll');
    expect(readPreferences(profile)).not.toHaveProperty('feePercent');
    localStorage.removeItem(preferenceKey(profile));
  });
  it('persists and serializes the all-shop scope without a fake shop PK or precise IDs', () => {
    const q = initialQuery('spu-roi', '?scope=all&spu_ids=TEST_OLD', { shopPk: '7', sort: 'purchasePriceMean' });
    expect(q.shopPk).toBe('all'); expect(q.spuIds).toEqual([]); expect(q.sort).toBe('roi_real');
    const params = queryParams(q, false);
    expect(params.get('scope')).toBe('all'); expect(params.has('shop_pk')).toBe(false);
    expect(params.has('spu_ids')).toBe(false);
    persistQuery('spu-roi', q);
    expect(initialQuery('spu-roi', '', readPreferences('spu-roi')).shopPk).toBe('all');
    localStorage.removeItem(preferenceKey('spu-roi'));
  });
  it('uses Vietnam midnight independently of the browser and shop region', () => {
    expect(reportingDate(new Date('2026-10-31T16:59:59Z'))).toBe('2026-10-31');
    expect(reportingDate(new Date('2026-10-31T17:00:00Z'))).toBe('2026-11-01');
  });
  it('deduplicates pasted identifiers', () => {
    expect(parseIds(' A，B A\n90071992547409931 ')).toEqual(['A', 'B', '90071992547409931']);
  });
  it('persists the listed-only filter and sends it as a server scope parameter', () => {
    const q = initialQuery('spu-roi', '?shop_pk=7', { listedOnly: true });
    expect(q.listedOnly).toBe(true);
    expect(queryParams(q, false).get('listed_only')).toBe('true');
    const fallback = initialQuery('spu-roi', '?shop_pk=7');
    expect(fallback.listedOnly).toBe(false);
    expect(queryParams(fallback, false).get('listed_only')).toBe('false');
  });
  it('keeps one preset when month-to-date equals a rolling window', () => {
    const presets = datePresets('2026-11-08');
    expect(presets.some((preset) => preset.id === '7')).toBe(false);
    expect(presets.find((preset) => preset.id === 'month')).toMatchObject({ start: '2026-11-01', end: '2026-11-07' });
  });
  it.each(['spu-roi', 'focused-spus'] as const)('restores the delisted filter for %s without conflicting with listed-only', (profile) => {
    const q = initialQuery(profile, '?shop_pk=7', { delistedOnly: true });
    persistQuery(profile, q);
    const restored = initialQuery(profile, '', readPreferences(profile));
    expect(restored).toMatchObject({ delistedOnly: true, listedOnly: false });
    expect(queryParams(restored, profile === 'focused-spus').get('delisted_only')).toBe('true');
    expect(initialQuery(profile, '', { listedOnly: true, delistedOnly: true })).toMatchObject({ listedOnly: true, delistedOnly: false });
    expect(queryParams(initialQuery(profile, ''), false).get('delisted_only')).toBe('false');
    localStorage.removeItem(preferenceKey(profile));
  });
});

it('keeps prediction reads only on the focused dashboard', () => {
  const standard = queryParams(initialQuery('spu-roi', '?shop_pk=7'), false);
  expect(standard.get('view')).toBe('table');
  expect(standard.has('projection_lookback_days')).toBe(false);
  const focused = queryParams(initialQuery('focused-spus', '?shop_pk=7', { projectionLookbackDays: 90 }), true);
  expect(focused.has('view')).toBe(false);
  expect(focused.get('projection_lookback_days')).toBe('90');
});

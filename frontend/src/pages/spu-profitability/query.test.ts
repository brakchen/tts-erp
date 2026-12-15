import { describe, expect, it } from 'vitest';
import { datePresets, initialQuery, parseAdDelivery, parseListingStatus, queryParams, preferenceKey, persistQuery, readPreferences, reportingDate, parseIds } from './query';

describe('profitability page scope', () => {
  it('resolves stored presets again while preserving fixed dates', () => {
    const saved = { datesTouched: true, wStart: '2020-01-01', wEnd: '2020-01-01' };
    const today = reportingDate(new Date());
    for (const profile of ['focused-spus', 'spu-roi'] as const) {
      expect(initialQuery(profile, '', { ...saved, presetId: 'today' })).toMatchObject({ wStart: today, wEnd: today });
      expect(initialQuery(profile, '', { ...saved, presetId: '7' }).wEnd).toBe(today);
      expect(initialQuery(profile, '', saved)).toMatchObject(saved);
    }
  });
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
    expect(q).toMatchObject({ wStart: '', wEnd: '', datesTouched: false });
    const params = queryParams(q, true);
    expect(Object.fromEntries(params)).toMatchObject({
      scope: 'focused', shop_pk: '7', profit_basis: 'model',
    });
    expect(params.has('spu_ids')).toBe(false);
    expect(params.has('w_start')).toBe(false);
    expect(params.has('w_end')).toBe(false);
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
  it.each([
    ['spu-roi', '?scope=all'], ['spu-roi', '?shop_pk=7'], ['focused-spus', '?shop_pk=7'],
  ] as const)('includes today in %s %s history and respects explicit dates', (profile, scope) => {
    const focused = profile === 'focused-spus';
    const q = initialQuery(profile, scope, { datesTouched: true, wStart: '', wEnd: '' });
    const params = queryParams(q, focused);
    expect(params.get('through_yesterday')).toBeNull();
    expect(params.has('w_start')).toBe(false);
    expect(params.has('w_end')).toBe(false);
    const start = '2026-12-11', end = '2026-12-13';
    for (const [wStart, wEnd] of [[start, ''], ['', end], [start, end]]) {
      const explicit = queryParams({ ...q, wStart, wEnd }, focused);
      expect(explicit.has('through_yesterday')).toBe(false);
      expect(explicit.get('w_start')).toBe(wStart || null);
      expect(explicit.get('w_end')).toBe(wEnd || null);
    }
  });
  it('deduplicates pasted identifiers', () => {
    expect(parseIds(' A，B A\n90071992547409931 ')).toEqual(['A', 'B', '90071992547409931']);
  });
  it('starts both dropdown filters at 全部 and maps the listing choice to server scope parameters', () => {
    const q = initialQuery('spu-roi', '?shop_pk=7', { listedOnly: true, delistedOnly: true });
    expect(q.listingStatus).toBe('all');
    expect(q.adDelivery).toBe('all');
    const params = queryParams(q, false);
    expect(params.get('listed_only')).toBe('false');
    expect(params.get('delisted_only')).toBe('false');
    expect(params.get('ad_delivery')).toBe('all');
    expect(queryParams({ ...q, listingStatus: 'listed' }, false).get('listed_only')).toBe('true');
    expect(queryParams({ ...q, listingStatus: 'delisted' }, false).get('delisted_only')).toBe('true');
    expect(queryParams({ ...q, adDelivery: 'active' }, false).get('ad_delivery')).toBe('active');
    expect(queryParams({ ...q, adDelivery: 'inactive' }, false).get('ad_delivery')).toBe('inactive');
  });
  it('falls back to 全部 for unknown dropdown values', () => {
    expect(parseListingStatus('listed')).toBe('listed');
    expect(parseListingStatus('TEST_unknown')).toBe('all');
    expect(parseAdDelivery('inactive')).toBe('inactive');
    expect(parseAdDelivery('')).toBe('all');
  });
  it('keeps 今天 on the first of a month and counts rolling days inclusively', () => {
    const options = datePresets('2027-01-01');
    expect(options[0]).toMatchObject({ label: '今天', start: '2027-01-01', end: '2027-01-01' });
    expect(options.find(({ id }) => id === '1')).toMatchObject({ start: '2026-12-31', end: '2026-12-31' });
    expect(options.find(({ id }) => id === '7')).toMatchObject({ start: '2026-12-26', end: '2027-01-01' });
    expect(options.find(({ id }) => id === '30')).toMatchObject({ start: '2026-12-03', end: '2027-01-01' });
  });
  it('keeps one preset when month-to-date equals a rolling window', () => {
    const presets = datePresets('2026-11-07');
    expect(presets.map(option => option.label)).toEqual(['今天', '昨天', '近 30 天', '本月', '全部历史']);
    expect(presets[0]).toMatchObject({ start: '2026-11-07', end: '2026-11-07' });
    expect(presets.some((preset) => preset.id === '7')).toBe(false);
    expect(presets.find((preset) => preset.id === 'month')).toMatchObject({ start: '2026-11-01', end: '2026-11-07' });
  });
  it.each(['spu-roi', 'focused-spus'] as const)('never restores %s dropdown filters from saved preferences', (profile) => {
    const q = initialQuery(profile, '?shop_pk=7');
    persistQuery(profile, { ...q, listingStatus: 'delisted', adDelivery: 'active' });
    const saved = readPreferences(profile);
    expect(saved).not.toHaveProperty('listedOnly');
    expect(saved).not.toHaveProperty('delistedOnly');
    const restored = initialQuery(profile, '', saved);
    expect(restored).toMatchObject({ listingStatus: 'all', adDelivery: 'all' });
    expect(queryParams(restored, profile === 'focused-spus').get('delisted_only')).toBe('false');
    localStorage.removeItem(preferenceKey(profile));
  });
});

it('reads the full overview with the projection sample window on both profiles', () => {
  const standard = queryParams(initialQuery('spu-roi', '?shop_pk=7'), false);
  expect(standard.get('view')).toBe('overview');
  expect(standard.get('profit_basis')).toBe('model');
  expect(standard.get('projection_lookback_days')).toBe('30');
  const focused = queryParams(initialQuery('focused-spus', '?shop_pk=7', { projectionLookbackDays: 90 }), true);
  expect(focused.get('view')).toBe('overview');
  expect(focused.get('profit_basis')).toBe('model');
  expect(focused.get('through_yesterday')).toBeNull();
  expect(focused.get('projection_lookback_days')).toBe('90');
});

it('keeps the exact focused date range, sort field and paging when opting into V15 projections', () => {
  const q = initialQuery('focused-spus', '?shop_pk=7&w_start=2026-12-01&w_end=2026-12-13');
  const params = queryParams({ ...q, sort: 'net_profit', offset: 100 }, true);
  expect(Object.fromEntries(params)).toMatchObject({
    scope: 'focused', shop_pk: '7', w_start: '2026-12-01', w_end: '2026-12-13',
    profit_basis: 'model', sort: 'net_profit', offset: '100',
  });
  expect(params.has('through_yesterday')).toBe(false);
});

it('uses one versioned model report for both views', () => {
  for (const focus of [true, false]) {
    const params = queryParams(initialQuery('spu-roi', '?shop_pk=7'), focus);
    expect(params.get('report_version')).toBe('2');
    expect(params.get('view')).toBe('overview');
    expect(params.get('profit_basis')).toBe('model');
  }
});

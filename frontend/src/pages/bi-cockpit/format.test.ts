import { describe, expect, it } from 'vitest';
import { decodeCockpit } from './contracts';
import { presetToRange } from './comparison';
import { formatInteger, formatMoney, formatRoi, timezoneLabel } from './format';

describe('cockpit display formatting', () => {
  it('renders server decimals without recomputing finance', () => {
    expect(formatMoney('1234.5678')).toBe('¥1,234.57');
    expect(formatMoney(null)).toBe('—');
    expect(formatInteger(4299)).toBe('4,299');
    expect(formatRoi('1.2345')).toBe('1.23');
  });

  it('keeps legacy UTC payloads distinct from the Vietnam calendar', () => {
    expect(timezoneLabel('UTC', 'all-shops-utc')).toContain('UTC');
    expect(timezoneLabel('Asia/Ho_Chi_Minh', 'shop')).toBe('越南时间（UTC+7）');
  });

  it('labels the pre-aggregated all-shops window as each shop local day', () => {
    expect(timezoneLabel('shop-local', 'all-shops-shop-local')).toBe('全部店铺 · 各店本地日界');
  });

  it('rejects a malformed payload instead of rendering partial numbers', () => {
    expect(() => decodeCockpit({})).toThrow('数据格式不符合约定');
    expect(() => decodeCockpit({ range: {}, scope: {}, currency: {}, totals: {}, previous: {}, series: [], shops: [], top_spus: [] })).toThrow();
  });
});


it('labels the unified Vietnam profitability calendar', () => {
  expect(timezoneLabel('Asia/Ho_Chi_Minh', 'vietnam')).toBe('越南时间（UTC+7）');
});

it('distinguishes today from complete Vietnam days across a year boundary', () => {
  const beforeMidnight = new Date('2026-12-31T16:59:59.999Z');
  const midnight = new Date('2027-01-01T01:00:00+08:00');
  expect(presetToRange('today', beforeMidnight)).toEqual({ start: '2026-12-31', end: '2026-12-31' });
  expect(presetToRange('today', midnight)).toEqual({ start: '2027-01-01', end: '2027-01-01' });
  expect(presetToRange('yesterday', beforeMidnight)).toEqual({ start: '2026-12-30', end: '2026-12-30' });
  expect(presetToRange('yesterday', midnight)).toEqual({ start: '2026-12-31', end: '2026-12-31' });
  expect(presetToRange('week', midnight)).toEqual({ start: '2026-12-26', end: '2027-01-01' });
  expect(presetToRange('month', midnight)).toEqual({ start: '2026-12-03', end: '2027-01-01' });
  expect(presetToRange('all', midnight)).toBeNull();
});

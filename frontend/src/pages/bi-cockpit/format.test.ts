import { describe, expect, it } from 'vitest';
import { decodeCockpit } from './contracts';
import { formatInteger, formatMoney, formatRoi, timezoneLabel } from './format';

describe('cockpit display formatting', () => {
  it('renders server decimals without recomputing finance', () => {
    expect(formatMoney('1234.5678')).toBe('¥1,234.57');
    expect(formatMoney(null)).toBe('—');
    expect(formatInteger(4299)).toBe('4,299');
    expect(formatRoi('1.2345')).toBe('1.23');
  });

  it('labels the all-shops UTC window instead of pretending it is shop-local', () => {
    expect(timezoneLabel('UTC', 'all-shops-utc')).toContain('UTC');
    expect(timezoneLabel('Asia/Ho_Chi_Minh', 'shop')).toContain('Asia/Ho_Chi_Minh');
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

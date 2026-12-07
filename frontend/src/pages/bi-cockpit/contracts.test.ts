import { describe, expect, it } from 'vitest';
import { decodeSeriesPoint } from './contracts';

const ROI_FIELDS = ['roi_real', 'roi_breakeven', 'ad_system_actual_roi', 'ad_system_breakeven_roi'] as const;

const point = {
  date: '2026-11-07',
  gmv: '100.0000',
  order_count: 3,
  ad_spend: '20.0000',
  net_profit: '12.0000',
  roi_real: '2.3456',
  roi_breakeven: '3.1200',
  ad_system_actual_roi: '1.9800',
  ad_system_breakeven_roi: null,
};

describe('cockpit daily series decoding', () => {
  it('keeps the four server ROI ratios on every daily point', () => {
    expect(decodeSeriesPoint(point)).toEqual(point);
  });

  it('keeps a day without a sample as an explicit null', () => {
    const decoded = decodeSeriesPoint({ ...point, roi_real: null, ad_system_breakeven_roi: null });
    expect(decoded.roi_real).toBeNull();
    expect(decoded.ad_system_breakeven_roi).toBeNull();
  });

  it('accepts a finite number for a server decimal', () => {
    expect(decodeSeriesPoint({ ...point, roi_real: 2.3456 }).roi_real).toBe('2.3456');
  });

  it.each(ROI_FIELDS)('rejects a missing %s field instead of assuming null', (field) => {
    const missing: Record<string, unknown> = { ...point };
    missing[field] = undefined;
    expect(() => decodeSeriesPoint(missing)).toThrow('数据格式不符合约定');
  });

  it.each(ROI_FIELDS)('rejects a malformed %s value', (field) => {
    const malformed: Record<string, unknown> = { ...point };
    malformed[field] = 'n/a';
    expect(() => decodeSeriesPoint(malformed)).toThrow('数据格式不符合约定');
  });
});

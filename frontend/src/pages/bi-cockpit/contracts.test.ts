import { describe, expect, it } from 'vitest';
import { decodeFreshnessOverview, decodeSeriesPoint } from './contracts';

const ROI_FIELDS = ['roi_real', 'roi_breakeven', 'ad_system_actual_roi', 'ad_system_breakeven_roi'] as const;

const point = {
  date: '2026-11-07',
  gmv: '100.0000',
  order_count: 3,
  ad_spend: '20.0000',
  net_profit: '12.0000',
  forecast_profit: '9.5432',
  roi_real: '2.3456',
  roi_breakeven: '3.1200',
  ad_system_actual_roi: '1.9800',
  ad_system_breakeven_roi: null,
};

describe('cockpit daily series decoding', () => {
  it('keeps the four server ROI ratios on every daily point', () => {
    expect(decodeSeriesPoint(point)).toEqual(point);
  });

  it('does not substitute net profit when a forecast is missing in a legacy response', () => {
    const { forecast_profit, ...legacy } = point;
    expect(decodeSeriesPoint(legacy)).toMatchObject({ forecast_profit: null, net_profit: point.net_profit });
    expect(decodeSeriesPoint({ ...point, forecast_profit: null }).forecast_profit).toBeNull();
    expect(decodeSeriesPoint(point).forecast_profit).toBe(forecast_profit);
    expect(() => decodeSeriesPoint({ ...point, forecast_profit: 'bad' })).toThrow();
  });

  it('keeps server forecast coverage, including the empty denominator, and rejects malformed counts', () => {
    const quality = { total_count: 0, covered_count: 0, estimated_count: 0, missing_count: 0, coverage_rate: null };
    expect(decodeSeriesPoint({ ...point, forecast_quality: quality }).forecast_quality).toEqual(quality);
    expect(() => decodeSeriesPoint({ ...point, forecast_quality: { ...quality, estimated_count: -1 } })).toThrow();
    expect(() => decodeSeriesPoint({ ...point, forecast_quality: { ...quality, coverage_rate: '2.0' } })).toThrow();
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

describe('sync freshness overview decoding', () => {
  const overview = {
    server_time: '2026-12-11T03:00:00+00:00',
    sources: [
      {
        key: 'ad_daily', label: '广告消耗', synced_at: '2026-12-11T02:50:00+00:00',
        scope: 'system', basis: 'rows', job_name: null, last_status: null,
        severity: 'ok', detail: 'plugin.ad_daily 最近写入（全店铺）', stale_48h: false,
      },
      {
        key: 'fx', label: '汇率', synced_at: null,
        scope: 'system', basis: 'none', job_name: 'fx.sync', last_status: null,
        severity: 'unknown', detail: '尚未同步', stale_48h: false,
      },
    ],
  };

  it('keeps the source fields the section renders', () => {
    expect(decodeFreshnessOverview(overview)).toEqual({
      server_time: overview.server_time,
      sources: [
        {
          key: 'ad_daily', label: '广告消耗', synced_at: '2026-12-11T02:50:00+00:00',
          severity: 'ok', last_status: null, detail: 'plugin.ad_daily 最近写入（全店铺）',
        },
        {
          key: 'fx', label: '汇率', synced_at: null,
          severity: 'unknown', last_status: null, detail: '尚未同步',
        },
      ],
    });
  });

  it('rejects a source without a severity', () => {
    const malformed = {
      server_time: overview.server_time,
      sources: [{ ...overview.sources[0], severity: undefined }],
    };
    expect(() => decodeFreshnessOverview(malformed)).toThrow('数据格式不符合约定');
  });

  it('rejects a non-string synced_at', () => {
    const malformed = {
      server_time: overview.server_time,
      sources: [{ ...overview.sources[0], synced_at: 42 }],
    };
    expect(() => decodeFreshnessOverview(malformed)).toThrow('数据格式不符合约定');
  });
});

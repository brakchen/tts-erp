import { expect, it } from 'vitest';
import { formatReportingTimestamp, formatSyncTime, reportingDate, shiftDay } from './reporting-time';

it('uses the same Vietnam midnight for calendar days, timestamps and tooltips', () => {
  expect(reportingDate(new Date('2026-12-31T16:59:59Z'))).toBe('2026-12-31');
  for (const stamp of ['2026-12-31T17:00:00Z', '2027-01-01T01:00:00+08:00', '2026-12-31T09:00:00-08:00']) {
    expect(reportingDate(new Date(stamp))).toBe('2027-01-01');
    expect(formatReportingTimestamp(stamp)).toBe('2027/01/01 00:00:00');
    expect(formatSyncTime(stamp)).toEqual({ label: '01/01 00:00', title: '2027/01/01 00:00:00 · 越南时间（UTC+7）' });
  }
});

it('does calendar arithmetic without local DST, including leap days', () => {
  expect(shiftDay('2024-03-01', -1)).toBe('2024-02-29');
  expect(shiftDay('2026-03-09', -7)).toBe('2026-03-02');
  expect(shiftDay('2027-01-01', -1)).toBe('2026-12-31');
});

it.each([null, undefined, '', '2026-12-31', '2026-12-31T17:00:00', 'invalidZ'])('does not invent a timezone for %s', value => {
  expect(formatReportingTimestamp(value)).toBe('—');
  expect(formatSyncTime(value)).toEqual({ label: '—', title: undefined });
});

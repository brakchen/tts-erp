/** Calendar for the four 经营分析 pages. API timestamps keep their original offset. */
export const REPORTING_TIME_ZONE = 'Asia/Ho_Chi_Minh';
export const REPORTING_TIME_LABEL = '越南时间（UTC+7）';

const calendar = new Intl.DateTimeFormat('en-CA', {
  timeZone: REPORTING_TIME_ZONE, year: 'numeric', month: '2-digit', day: '2-digit',
});
const clock = new Intl.DateTimeFormat('en-GB', {
  timeZone: REPORTING_TIME_ZONE, hourCycle: 'h23', hour: '2-digit', minute: '2-digit', second: '2-digit',
});

export function reportingDate(now: Date): string {
  const parts = calendar.formatToParts(now);
  return ['year', 'month', 'day'].map(kind => parts.find(part => part.type === kind)!.value).join('-');
}

/** Shift a calendar date, not an instant. Avoid the browser's timezone and DST. */
export function shiftDay(day: string, days: number): string {
  const [year, month, date] = day.split('-').map(Number);
  return new Date(Date.UTC(year, month - 1, date + days)).toISOString().slice(0, 10);
}

/** Format an absolute timestamp. A plain reporting date must not be shifted. */
export function formatReportingTimestamp(value: unknown): string {
  if (typeof value !== 'string' || !/(Z|[+-]\d\d:?\d\d)$/i.test(value)) return '—';
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return '—';
  return reportingDate(date).replaceAll('-', '/') + ' ' + clock.format(date);
}

/** The summary and its hover text must use the same local day. */
export function formatSyncTime(value: unknown) {
  const full = formatReportingTimestamp(value);
  if (full === '—') return { label: full, title: undefined };
  return { label: full.slice(5, 16), title: `${full} · ${REPORTING_TIME_LABEL}` };
}

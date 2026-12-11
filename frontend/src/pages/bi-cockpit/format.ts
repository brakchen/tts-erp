import type { DecimalText } from './contracts';

const money = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const integer = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 0 });
const compact = new Intl.NumberFormat('zh-CN', { notation: 'compact', maximumFractionDigits: 1 });

/** Presentation-only: backend owns the decimal value and its precision. */
export function formatMoney(value: DecimalText): string {
  const number = toNumber(value);
  return number === null ? '—' : `¥${money.format(number)}`;
}

export function formatInteger(value: number | null): string {
  return value === null || !Number.isFinite(value) ? '—' : integer.format(value);
}

export function formatCompact(value: DecimalText): string {
  const number = toNumber(value);
  return number === null ? '—' : compact.format(number);
}

export function formatRoi(value: DecimalText): string {
  const number = toNumber(value);
  return number === null ? '—' : number.toFixed(2);
}

export interface DisplayChange {
  /** Presentation-only change versus the previous equal-length window. */
  text: string;
  direction: 'up' | 'down' | 'flat';
}

export function displayChange(current: DecimalText, previous: DecimalText): DisplayChange | null {
  const currentValue = toNumber(current);
  const previousValue = toNumber(previous);
  if (currentValue === null || previousValue === null) return null;
  if (previousValue === 0) return null;
  const ratio = (currentValue - previousValue) / Math.abs(previousValue);
  const direction = ratio > 0.0005 ? 'up' : ratio < -0.0005 ? 'down' : 'flat';
  return { text: `${ratio > 0 ? '+' : ''}${(ratio * 100).toFixed(1)}%`, direction };
}

export function toNumber(value: DecimalText): number | null {
  if (value === null || value === '') return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

export function formatDateRange(start: string | null, end: string | null): string {
  return start !== null && end !== null ? `${start} — ${end}` : '不限';
}

export function timezoneLabel(timezone: string, source: string): string {
  if (source === 'vietnam') return '越南时间（UTC+7）';
  if (source === 'all-shops-utc') return '全部店铺 · UTC 日界';
  if (source === 'all-shops-shop-local') return '全部店铺 · 各店本地日界';
  return `店铺本地 · ${timezone}`;
}

const syncTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Ho_Chi_Minh',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
});

/** Sync timestamps render in the reporting timezone (越南时间, UTC+7). */
export function formatSyncTime(value: string | null): string {
  if (value === null) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '—' : syncTime.format(date);
}

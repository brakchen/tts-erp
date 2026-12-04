export const filterKeys = ['endpoint_host', 'endpoint_path', 'status', 'is_whitelisted', 'method', 'hasError', 'from', 'to'] as const;
export type Filters = Record<typeof filterKeys[number], string>;
export type RelativeDays = 1 | 7 | 30 | null;
export interface MonitorQuery { filters: Filters; offset: number; requestId: string | null; relativeDays: RelativeDays }

export function dateRange(days: number): Pick<Filters, 'from' | 'to'> {
  const today = new Date(); const start = new Date(today);
  start.setUTCDate(start.getUTCDate() - days + 1);
  return { from: start.toISOString().slice(0, 10), to: today.toISOString().slice(0, 10) };
}
export function emptyFilters(): Filters {
  return { endpoint_host: '', endpoint_path: '', status: '', is_whitelisted: '', method: '', hasError: '', from: '', to: '' };
}
export function readQuery(): MonitorQuery {
  const params = new URLSearchParams(window.location.search);
  const filters = emptyFilters();
  for (const key of filterKeys) if (params.has(key)) filters[key] = params.get(key) ?? '';
  const relative = Number(params.get('range'));
  const relativeDays: RelativeDays = relative === 1 || relative === 7 || relative === 30 ? relative
    : !params.has('from') && !params.has('to') && params.get('allTime') !== 'true' ? 7 : null;
  if (relativeDays !== null) Object.assign(filters, dateRange(relativeDays));
  const offset = Number(params.get('offset') ?? 0);
  return { filters, offset: Number.isSafeInteger(offset) && offset >= 0 ? offset : 0, requestId: params.get('requestId') || null, relativeDays };
}
export function filterQuery(filters: Filters): string {
  // Explicit bounds (including open/unbounded ranges) prevent the legacy
  // stats endpoint's implicit seven-day defaults from changing query scope.
  const params = new URLSearchParams({ allTime: 'true' });
  for (const key of filterKeys) if (filters[key]) params.set(key, filters[key]);
  return params.toString();
}
export function writeQuery(query: MonitorQuery, replace = false) {
  const params = new URLSearchParams(filterQuery(query.filters));
  if (query.relativeDays !== null) {
    params.delete('from'); params.delete('to'); params.set('range', String(query.relativeDays));
  }
  if (query.offset) params.set('offset', String(query.offset));
  if (query.requestId) params.set('requestId', query.requestId);
  const url = `${window.location.pathname}?${params}${window.location.hash}`;
  window.history[replace ? 'replaceState' : 'pushState'](null, '', url);
}
export function refreshRelative(query: MonitorQuery): MonitorQuery {
  if (query.relativeDays === null) return query;
  const range = dateRange(query.relativeDays);
  return range.from === query.filters.from && range.to === query.filters.to ? query
    : { ...query, filters: { ...query.filters, ...range }, offset: 0, requestId: null };
}
export function validFilters(filters: Filters): boolean {
  const validDate = (value: string) => !value || (/^\d{4}-\d{2}-\d{2}$/.test(value)
    && Number.isFinite(Date.parse(`${value}T00:00:00Z`)) && new Date(`${value}T00:00:00Z`).toISOString().slice(0, 10) === value);
  return validDate(filters.from) && validDate(filters.to) && (!filters.from || !filters.to || filters.from <= filters.to)
    && (!filters.status || /^\d{3}$/.test(filters.status))
    && ['', 'true', 'false'].includes(filters.is_whitelisted) && ['', 'true', 'false'].includes(filters.hasError);
}

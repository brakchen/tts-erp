import { useEffect, useState } from 'react';
import { Button, Input, Label, ListBox, Select, TextField } from '@heroui/react';
import type { PageProps } from '../../shared/contracts';
import { useOperationToast } from '../../shared/operation-toast';
import { openDatePicker } from '../../shared/date-input';
import RequestRecords from '../intercept-requests';
import StatsOverview from './StatsOverview';
import { dateRange, emptyFilters, filterKeys, filterQuery, readQuery, refreshRelative, validFilters, writeQuery, type Filters, type MonitorQuery, type RelativeDays } from './query';

export default function InterceptMonitor({ bootstrap }: PageProps) {
  const [query, setQuery] = useState<MonitorQuery>(readQuery);
  const [draft, setDraft] = useState(query.filters);
  const [draftRelativeDays, setDraftRelativeDays] = useState<RelativeDays>(query.relativeDays);
  const [refresh, setRefresh] = useState(0);
  const notify = useOperationToast();
  const canStats = bootstrap.pageCapabilities?.interceptStats === true;
  const canRecords = bootstrap.pageCapabilities?.interceptRequests === true;
  const search = filterQuery(query.filters);
  useEffect(() => {
    writeQuery(readQuery(), true);
    const pop = () => { const next = readQuery(); setQuery(next); setDraft(next.filters); setDraftRelativeDays(next.relativeDays); };
    window.addEventListener('popstate', pop);
    if (window.location.hash === '#records') document.getElementById('records')?.scrollIntoView?.();
    return () => window.removeEventListener('popstate', pop);
  }, []);
  function commit(next: MonitorQuery) {
    setQuery(next); writeQuery(next);
  }
  function refreshRange() {
    const next = refreshRelative(query);
    if (next === query) return false;
    setQuery(next); writeQuery(next, true);
    setDraft((previous) => ({ ...previous,
      from: previous.from === query.filters.from ? next.filters.from : previous.from,
      to: previous.to === query.filters.to ? next.filters.to : previous.to,
    }));
    setDraftRelativeDays((previous) => previous === query.relativeDays ? next.relativeDays : previous);
    return true;
  }
  function apply(filters: Filters, records = false, relativeDays: RelativeDays = null) {
    const trimmed = Object.fromEntries(filterKeys.map((key) => [key, filters[key].trim()])) as Filters;
    if (relativeDays !== null) Object.assign(trimmed, dateRange(relativeDays));
    if (!validFilters(trimmed)) { notify.warning('请检查筛选条件', '起止日期须有效且起始不晚于截止；状态码填写三位数字。'); return; }
    setDraft(trimmed); setDraftRelativeDays(relativeDays); commit({ filters: trimmed, offset: 0, requestId: null, relativeDays }); setRefresh((value) => value + 1);
    if (records) { const region = document.getElementById('records'); region?.scrollIntoView?.({ behavior: 'smooth', block: 'start' }); region?.focus({ preventScroll: true }); }
  }
  function applyDate(days: RelativeDays) {
    const nextFilters = { ...query.filters, ...(days === null ? { from: '', to: '' } : dateRange(days)) };
    if (!validFilters(nextFilters)) { notify.warning('请检查筛选条件', '起止日期须有效且起始不晚于截止；状态码填写三位数字。'); return; }
    setDraft((previous) => ({ ...previous, from: nextFilters.from, to: nextFilters.to })); setDraftRelativeDays(days);
    commit({ filters: nextFilters, offset: 0, requestId: null, relativeDays: days }); setRefresh((value) => value + 1);
  }
  if (!canStats && !canRecords) return <p>当前没有拦截监控的页面权限，请联系管理员。</p>;
  return <div className="erp-page">
    <div className="flex flex-wrap items-center justify-between gap-3"><p className="text-sm text-muted">按 UTC 查询采集请求，统计与记录共用筛选范围。</p><Button variant="secondary" onPress={() => { refreshRange(); setRefresh((value) => value + 1); }}>刷新全部</Button></div>
    <form aria-label="拦截监控筛选" className="erp-panel space-y-3" onSubmit={(event) => { event.preventDefault(); apply(draft, false, draftRelativeDays); }}>
      <div className="flex flex-wrap gap-2">{([1, 7, 30] as const).map((days) => <Button type="button" key={days} size="sm" variant="secondary" onPress={() => applyDate(days)}>{days === 1 ? '今日' : `最近 ${days} 天`}</Button>)}<Button type="button" size="sm" variant="secondary" onPress={() => applyDate(null)}>不限时间</Button></div>
      <div className="flex flex-wrap items-end gap-3">
        {([{ key: 'from', label: '起始（UTC）', type: 'date' }, { key: 'to', label: '截止（UTC）', type: 'date' },
          { key: 'endpoint_host', label: '域名（精确）' }, { key: 'endpoint_path', label: '路径（包含）' }, { key: 'status', label: '状态码' }] as const).map((field) =>
          <TextField key={field.key} className={`erp-field ${'type' in field ? '' : field.key === 'status' ? 'erp-field-short' : 'erp-field-search'}`} value={draft[field.key]} onChange={(value) => { setDraft((previous) => ({ ...previous, [field.key]: value })); if (field.key === 'from' || field.key === 'to') setDraftRelativeDays(null); }}>
            <Label>{field.label}</Label><Input type={'type' in field ? field.type : 'text'} onClick={'type' in field ? openDatePicker : undefined} />
          </TextField>)}
        {([{ key: 'method', label: '方法', options: [['GET', 'GET'], ['POST', 'POST'], ['PUT', 'PUT'], ['PATCH', 'PATCH'], ['DELETE', 'DELETE'], ['HEAD', 'HEAD'], ['OPTIONS', 'OPTIONS']] },
          { key: 'is_whitelisted', label: '白名单', options: [['true', '是'], ['false', '否']] },
          { key: 'hasError', label: '错误记录', options: [['true', '有错误'], ['false', '无错误']] }] as const).map((field) => <Select key={field.key} className="w-36" value={draft[field.key] || 'all'} onChange={(key) => { if (typeof key === 'string') setDraft((previous) => ({ ...previous, [field.key]: key === 'all' ? '' : key })); }}>
            <Label>{field.label}</Label><Select.Trigger><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox>
              <ListBox.Item id="all" textValue="全部">全部</ListBox.Item>{field.options.map(([value, label]) => <ListBox.Item key={value} id={value} textValue={label}>{label}</ListBox.Item>)}
            </ListBox></Select.Popover>
          </Select>)}
        <Button type="submit">查询</Button><Button variant="secondary" onPress={() => apply({ ...emptyFilters(), ...dateRange(7) }, false, 7)}>重置</Button>
      </div>
    </form>
    {canStats && <StatsOverview rootPath={bootstrap.rootPath} query={search} refresh={refresh} appliedFilters={query.filters} refreshRange={refreshRange}
      drill={canRecords ? (filter) => apply({ ...query.filters, ...filter }, true, 'from' in filter || 'to' in filter ? null : query.relativeDays) : undefined} />}
    {canRecords && <RequestRecords bootstrap={bootstrap} query={search} offset={query.offset} refresh={refresh} requestId={query.requestId}
      refreshRange={refreshRange} onPage={(offset) => commit({ ...query, offset, requestId: null })} onSelect={(requestId) => commit({ ...query, requestId })} />}
  </div>;
}

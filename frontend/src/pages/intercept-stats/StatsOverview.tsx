import { Button, Table } from '@heroui/react';
import type { Filters } from './query';
import { useCaptureRead } from './useCaptureRead';
import DailyChart, { type DailyCount } from './DailyChart';

interface Distribution { label: string; count: number; percentage: string }
interface Stats {
  total_requests: number; whitelisted_requests: number; today_requests: number; error_requests: number;
  by_host: Distribution[]; by_method: Distribution[]; by_status: Distribution[]; daily: DailyCount[];
}
const record = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
const count = (value: unknown): value is number => typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
function decode(value: unknown): Stats {
  if (!record(value) || !['total_requests', 'whitelisted_requests', 'today_requests', 'error_requests'].every((key) => count(value[key])) ||
    !['by_host', 'by_method', 'by_status'].every((key) => Array.isArray(value[key]) && value[key].every((row: unknown) => record(row) && typeof row.label === 'string' && count(row.count) && typeof row.percentage === 'string' && /^\d+(\.\d+)?$/.test(row.percentage))) ||
    !Array.isArray(value.daily) || !value.daily.every((row: unknown) => {
      if (!record(row) || !count(row.count) || typeof row.date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(row.date)) return false;
      const timestamp = Date.parse(`${row.date}T00:00:00Z`);
      return Number.isFinite(timestamp) && new Date(timestamp).toISOString().slice(0, 10) === row.date;
    })) throw new Error('统计响应格式错误');
  return value as unknown as Stats;
}
const number = (value: number) => value.toLocaleString('en-US');
type Drill = (filter: Partial<Filters>) => void;
function DistributionTable({ title, rows, field, drill }: { title: string; rows: Distribution[]; field: keyof Filters; drill?: Drill }) {
  return <section className="min-w-0 space-y-2"><h3>{title}分布{title === '域名' ? '（前 10）' : ''}</h3>
    <Table variant="secondary" className="erp-table"><Table.ScrollContainer className="erp-table-scroll" tabIndex={0} role="region" aria-label={`${title}分布横向滚动区域`}><Table.Content className="erp-table-content" aria-label={`${title}分布`}>
      <Table.Header className="erp-table-head"><Table.Column className="erp-table-column" isRowHeader>{title}</Table.Column><Table.Column className="erp-table-column erp-table-number">请求数</Table.Column><Table.Column className="erp-table-column erp-table-number">占比（服务端）</Table.Column></Table.Header>
      <Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">暂无{title}数据</div>}>{rows.map((row, index) => <Table.Row className="erp-table-row" key={index} id={index}>
        <Table.Cell className="erp-table-cell" focusMode="child">{drill && row.label !== '未知' ? <Button variant="tertiary" size="sm" className="h-auto max-w-full whitespace-normal break-all text-left" onPress={() => drill({ [field]: row.label })}>{row.label}</Button> : <span className="break-all">{row.label}</span>}</Table.Cell>
        <Table.Cell className="erp-table-cell erp-table-number">{number(row.count)}</Table.Cell><Table.Cell className="erp-table-cell erp-table-number">{row.percentage}%</Table.Cell>
      </Table.Row>)}</Table.Body>
    </Table.Content></Table.ScrollContainer></Table>
  </section>;
}
export default function StatsOverview({ rootPath, query, refresh, drill, appliedFilters, refreshRange }: { rootPath: string; query: string; refresh: number; drill?: Drill; appliedFilters: Filters; refreshRange: () => boolean }) {
  const state = useCaptureRead(rootPath, `/v2/intercept/requests/stats?${query}`, decode, '统计', refresh);
  const stats = state.data;
  return <section aria-label="统计概览" aria-busy={state.loading} className="min-w-0 space-y-4">
    <div className="flex flex-wrap items-center justify-between gap-3"><h2 className="text-lg font-semibold">统计概览</h2><Button variant="secondary" isDisabled={state.loading || state.blocked} onPress={() => { if (!refreshRange()) state.retry(); }}>刷新统计</Button></div>
    <div className="grid gap-3 sm:grid-cols-3">{([
      ['总请求数', stats?.total_requests, undefined], ['白名单命中', stats?.whitelisted_requests, { is_whitelisted: 'true' }], ['错误请求', stats?.error_requests, { hasError: 'true' }],
    ] as const).map(([label, value, filter]) => <section key={label} aria-label={label} className="erp-metric"><h3>{label}</h3><p>{value === undefined ? '—' : number(value)}</p>{filter && drill && <Button variant="tertiary" size="sm"
      isDisabled={value === undefined || Object.entries(filter).some(([key, target]) => Boolean(appliedFilters[key as keyof Filters]) && appliedFilters[key as keyof Filters] !== target)}
      onPress={() => drill(filter)}>筛选{label}</Button>}</section>)}</div>
    <p className="text-sm text-muted" aria-label="今日请求（UTC）">今日请求（UTC）：{stats ? number(stats.today_requests) : '—'}；使用当前非日期筛选，不受所选日期范围限制。</p>
    <div className="erp-panel min-w-0 space-y-3"><h3>每日请求（UTC）</h3>{stats ? stats.daily.length > 0 ? <DailyChart rows={stats.daily} /> : <p>暂无每日数据</p> : <p>—</p>}
      {stats && <details><summary className="cursor-pointer">每日明细与分布</summary><div className="mt-3 space-y-4">
        <Table variant="secondary" className="erp-table"><Table.ScrollContainer className="erp-table-scroll" tabIndex={0} role="region" aria-label="每日请求横向滚动区域"><Table.Content aria-label="每日请求（UTC）" className="erp-table-content erp-compact-table">
          <Table.Header className="erp-table-head"><Table.Column isRowHeader className="erp-table-column">日期（UTC）</Table.Column><Table.Column className="erp-table-column">请求数</Table.Column></Table.Header>
          <Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">暂无每日记录</div>}>{stats.daily.map((row) => <Table.Row className="erp-table-row" key={row.date} id={row.date}><Table.Cell className="erp-table-cell" focusMode="child">{drill ? <Button size="sm" variant="tertiary" onPress={() => drill({ from: row.date, to: row.date })}>{row.date}</Button> : row.date}</Table.Cell><Table.Cell className="erp-table-cell">{number(row.count)}</Table.Cell></Table.Row>)}</Table.Body>
        </Table.Content></Table.ScrollContainer></Table>
        <div className="grid min-w-0 items-start gap-4 lg:grid-cols-3"><DistributionTable title="域名" field="endpoint_host" rows={stats.by_host} drill={drill} /><DistributionTable title="方法" field="method" rows={stats.by_method} drill={drill} /><DistributionTable title="状态码" field="status" rows={stats.by_status} drill={drill} /></div>
      </div></details>}
    </div>
  </section>;
}

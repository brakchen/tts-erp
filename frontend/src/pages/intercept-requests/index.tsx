import { Button, Table } from '@heroui/react';
import type { PageProps } from '../../shared/contracts';
import OffsetPagination from '../../shared/OffsetPagination';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import { useCaptureRead } from '../intercept-stats/useCaptureRead';
import { decodeRequests, formatTime } from './contracts';
import RequestDetail from './RequestDetail';

interface Props extends PageProps {
  query: string; offset: number; refresh: number; requestId: string | null;
  onPage: (offset: number) => void; onSelect: (id: string | null) => void;
  refreshRange?: () => boolean;
}
const pageSize = 100;
// 虚拟化表格按 1fr 均分列宽：不换行的时间表头与「查看详情」按钮需要最小宽度，否则窄屏会溢出到相邻单元格；时间戳、方法名与耗时也按实测给足宽度，避免在词中间折断。
const columnMinWidths: Record<string, number> = { '时间（UTC）': 216, '方法': 96, '域名': 160, '路径': 180, '状态': 80, '耗时': 104, '白名单': 88, '详情': 96 };
const columnLabels = ['时间（UTC）', '方法', '域名', '路径', '状态', '耗时', '白名单', '详情'];

/** Metadata only until a user explicitly opens the full request detail. */
export default function RequestRecords({ bootstrap, query, offset, refresh, requestId, onPage, onSelect, refreshRange }: Props) {
  const list = useCaptureRead(bootstrap.rootPath, `/v2/intercept/requests?${query}&limit=${pageSize}&offset=${offset}`, decodeRequests, '列表', refresh);
  const total = list.data?.total;
  return <section id="records" tabIndex={-1} aria-label="拦截记录" aria-busy={list.loading} className="min-w-0 space-y-3 scroll-mt-4">
    <div className="flex flex-wrap items-center justify-between gap-3"><div><h2 className="text-lg font-semibold">请求记录</h2><p aria-live="polite">{total == null ? '共 — 条' : `共 ${total.toLocaleString('en-US')} 条`}</p></div>
      <Button variant="secondary" isDisabled={list.loading || list.blocked} onPress={() => { if (!refreshRange?.()) list.retry(); }}>刷新记录</Button></div>
    {list.data ? <VirtualizedTable variant="secondary" className="erp-table" aria-label="拦截记录" contentClassName="erp-table-content min-w-[65rem]" scrollContainerProps={{ 'aria-label': '记录表格横向滚动区域' }}>
      <Table.Header className="erp-table-head">{columnLabels.map((label, index) => <Table.Column className="erp-table-column" key={label} isRowHeader={index === 0} minWidth={columnMinWidths[label]}>{label}</Table.Column>)}</Table.Header>
      <Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">暂无记录</div>}>{list.data.requests.map((item) => <Table.Row className="erp-table-row" key={item.request_id} id={item.request_id} onAction={() => onSelect(item.request_id)}>
        <Table.Cell className="erp-table-cell">{formatTime(item.captured_at)}</Table.Cell><Table.Cell className="erp-table-cell">{item.method}</Table.Cell>
        <Table.Cell className="erp-table-cell"><span className="break-all">{item.endpoint_host}</span></Table.Cell><Table.Cell className="erp-table-cell"><span className="break-all">{item.endpoint_path}</span></Table.Cell>
        <Table.Cell className="erp-table-cell">{item.response_status ?? '—'}</Table.Cell><Table.Cell className="erp-table-cell">{item.duration_ms == null ? '—' : `${item.duration_ms}ms`}</Table.Cell>
        <Table.Cell className="erp-table-cell">{item.is_whitelisted ? '是' : '否'}</Table.Cell><Table.Cell className="erp-table-cell" focusMode="child"><Button className="erp-table-action" variant="secondary" size="sm" onPress={() => onSelect(item.request_id)}>查看详情</Button></Table.Cell>
      </Table.Row>)}</Table.Body>
    </VirtualizedTable> : <p>—</p>}
    <OffsetPagination label="拦截记录分页" offset={offset} pageSize={pageSize} total={total} disabled={list.loading || list.blocked} onPage={onPage} />
    <RequestDetail rootPath={bootstrap.rootPath} requestId={requestId} close={() => onSelect(null)} />
  </section>;
}

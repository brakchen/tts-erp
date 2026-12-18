import { useEffect, useRef, useState } from 'react';
import { Button, Table } from '@heroui/react';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import { useOperationToast } from '../../shared/operation-toast';
import { CampaignStatusBadge, CampaignStatusTime, campaignStatusNote } from '../../shared/CampaignStatus';
import { formatReportingTimestamp, REPORTING_TIME_LABEL } from '../../shared/reporting-time';
import type { AdRow } from './contracts';
import { displayDecimal, sorts, type Query, type Sort } from './query';
export const columnLabels = ['日期', '店铺', '计划', '商品', '消耗 USD', '归因订单', '归因 GMV USD', '源 ROI', '最近更新'];
// 虚拟化表格按 1fr 均分列宽，不换行的时间戳与状态徽标需要最小宽度，否则内容会溢出到相邻单元格。
const columnMinWidths: Record<Sort, number> = { day: 120, shop: 236, campaign: 228, product: 252, spend: 112, orders: 108, gmv: 148, roi: 104, updated_at: 180 };
export function displayRoi(value: string | null) { return value === null ? '—' : `${displayDecimal(value)}×`; }
function AdTime({ value }: { value: string | null }) {
  const displayTime = formatReportingTimestamp(value);
  if (!value || displayTime === '—') return <>—</>;
  return <time className="whitespace-nowrap" dateTime={value} title={REPORTING_TIME_LABEL}>{displayTime}</time>;
}
function AdDetails({ item, close }: { item: AdRow; close: () => void }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.focus(); }, []);
  return <section id={`ad-detail-${item.id}`} aria-labelledby={`ad-detail-title-${item.id}`} className="erp-panel space-y-3" onKeyDown={(event) => { if (event.key === 'Escape') { event.stopPropagation(); close(); } }}>
    <h2 ref={heading} tabIndex={-1} id={`ad-detail-title-${item.id}`}>记录详情 {item.campaign_id}</h2>
    <Button size="sm" variant="secondary" onPress={close}>关闭记录详情 {item.campaign_id}</Button>
    <dl className="grid gap-2 sm:grid-cols-2"><div><dt>数据接口</dt><dd className="break-all">{item.endpoint}</dd></div><div><dt>记录 ID</dt><dd>{item.id}</dd></div><div><dt>首次写入</dt><dd><AdTime value={item.created_at} /></dd></div><div><dt>最近更新</dt><dd><AdTime value={item.updated_at} /></dd></div></dl>
    <h3 className="font-semibold">额外采集指标</h3><pre className="max-h-80 overflow-auto whitespace-pre-wrap break-all">{JSON.stringify(item.metrics_extra, null, 2)}</pre>
  </section>;
}
function CopyId({ value, kind }: { value: string; kind: string }) {
  const notify = useOperationToast();
  async function copy() {
    try { await navigator.clipboard.writeText(value); notify.success('已复制'); }
    catch { notify.failure('复制失败', '请手动选择 ID'); }
  }
  return <div><code className="break-all">{value || '—'}</code> <Button size="sm" variant="ghost" aria-label={`复制${kind} ID ${value}`} isDisabled={!value} onPress={() => { void copy(); }}>复制</Button></div>;
}
export default function AdTable({ items, query, disabled, onSort }: { items: AdRow[]; query: Query; disabled: boolean; onSort: (sort: Sort) => void }) {
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const triggers = useRef(new Map<string, HTMLButtonElement>());
  useEffect(() => {
    const visible = new Set(items.map((item) => String(item.id)));
    setExpanded((previous) => new Set([...previous].filter((id) => visible.has(id))));
  }, [items]);
  function close(id: string) {
    setExpanded((previous) => { const next = new Set(previous); next.delete(id); return next; });
    triggers.current.get(id)?.focus();
  }
  function toggle(id: string) {
    setExpanded((previous) => { const next = new Set(previous); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  }
  return <div className="space-y-3">
    <p className="text-sm" role="note">{campaignStatusNote}</p>
    <VirtualizedTable variant="secondary" className="erp-table" aria-label="广告日明细" contentClassName="w-full min-w-[1920px] text-sm erp-table-content"
      scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': '广告明细表格滚动区域', tabIndex: 0 }}
      sortDescriptor={{ column: query.sort, direction: query.order === 'asc' ? 'ascending' : 'descending' }}
      onSortChange={(descriptor) => { if (!disabled) onSort(descriptor.column as Sort); }}>
        <Table.Header className="erp-table-head">{sorts.map((key, index) => <Table.Column key={key} id={key} isRowHeader={index === 0} minWidth={columnMinWidths[key]} className="p-3 text-left whitespace-nowrap erp-table-column" allowsSorting={!disabled}>
          {({ sortDirection }) => <Table.SortableColumnHeader className="erp-table-action justify-start gap-1" sortDirection={sortDirection}>{columnLabels[index]}</Table.SortableColumnHeader>}
        </Table.Column>)}<Table.Column id="campaignStatus" minWidth={156} className="erp-table-column">当前计划状态</Table.Column><Table.Column id="statusSyncedAt" minWidth={180} className="erp-table-column">状态最后同步</Table.Column><Table.Column id="detail" minWidth={88} className="erp-table-column">详情</Table.Column></Table.Header>
        <Table.Body className="erp-table-body">{items.map((item) => <Table.Row key={item.id} id={String(item.id)} className="border-b align-top erp-table-row">
          <Table.Cell className="p-3 whitespace-nowrap erp-table-cell">{item.day ?? '—'}</Table.Cell>
          <Table.Cell className="p-3 erp-table-cell"><strong>{item.shop_name ?? item.seller_id}</strong><div className="break-all">shop {item.seller_id}</div><div className="break-all">adv {item.advertiser_id}</div></Table.Cell>
          <Table.Cell className="p-3 erp-table-cell" focusMode="child"><CopyId value={item.campaign_id} kind="计划" /></Table.Cell>
          <Table.Cell className="p-3 erp-table-cell" focusMode="child"><CopyId value={item.product_id} kind="商品" /></Table.Cell>
          <Table.Cell className="p-3 text-right whitespace-nowrap erp-table-cell erp-table-number">{displayDecimal(item.mixed_real_cost)}</Table.Cell>
          <Table.Cell className="p-3 text-right erp-table-cell erp-table-number">{displayDecimal(item.onsite_roi2_shopping_sku)}</Table.Cell>
          <Table.Cell className="p-3 text-right whitespace-nowrap erp-table-cell erp-table-number">{displayDecimal(item.onsite_roi2_shopping_value)}</Table.Cell>
          <Table.Cell className="p-3 text-right whitespace-nowrap erp-table-cell erp-table-number">{displayRoi(item.onsite_mixed_real_roi2_shopping)}</Table.Cell>
          <Table.Cell className="p-3 erp-table-cell"><AdTime value={item.updated_at} /></Table.Cell>
          <Table.Cell className="p-3 erp-table-cell"><CampaignStatusBadge status={item.campaignStatus} /></Table.Cell>
          <Table.Cell className="p-3 erp-table-cell"><CampaignStatusTime status={item.campaignStatus} /></Table.Cell>
          <Table.Cell className="p-3 erp-table-cell" focusMode="child"><Button className="erp-table-action" ref={(element) => { if (element) triggers.current.set(String(item.id), element); else triggers.current.delete(String(item.id)); }} size="sm" variant="secondary" aria-expanded={expanded.has(String(item.id))} aria-controls={`ad-detail-${item.id}`} aria-label={`更多详情 ${item.campaign_id}`} onPress={() => expanded.has(String(item.id)) ? close(String(item.id)) : toggle(String(item.id))}>{expanded.has(String(item.id)) ? '收起' : '更多'}</Button></Table.Cell>
        </Table.Row>)}</Table.Body>
    </VirtualizedTable>
    {/* React Aria rows retain a fixed cell collection; expanded records remain
        adjacent to their table instead of introducing an unsupported colSpan. */}
    {items.filter((item) => expanded.has(String(item.id))).map((item) => <AdDetails key={item.id} item={item} close={() => close(String(item.id))} />)}
  </div>;
}

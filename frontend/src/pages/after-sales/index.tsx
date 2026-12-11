import PageIntro from '../../shared/PageIntro';
import OffsetPagination from '../../shared/OffsetPagination';
import { useEffect, useMemo, useState } from 'react';
import { Alert, Button, Table } from '@heroui/react';
import { ApiError, requestJson, scheduleReadDelay } from '../../shared/api/client';
import type { PageProps } from '../../shared/contracts';

interface AfterSalesLine {
  externalCaseLineId: string | null; quantity: string | null; refundAmount: string | null;
  currency: string | null; productName: string | null; variantName: string | null;
  shouldReplenishStock: boolean | null;
}
interface AfterSalesCase {
  casePk: number; externalCaseId: string; shopPk: number; orderPk: number; orderId: string;
  caseType: string; status: string | null; reasonCode: string | null; reasonText: string | null;
  refundAmount: string | null; currency: string | null;
  createdAtSource: string | null; updatedAtSource: string | null; lines: AfterSalesLine[];
}
interface AfterSalesPageData { items: AfterSalesCase[]; total: number; limit: number; offset: number }
interface StatusOptions { statusesByCaseType: Record<string, string[]> }

const CASE_TYPE_LABELS: Record<string, string> = {
  CANCEL: '订单取消', REFUND_ONLY: '仅退款', RETURN_AND_REFUND: '退货退款',
};
const STATUS_LABELS: Record<string, string> = {
  CANCELLATION_REQUEST_COMPLETE: '取消完成',
  RETURN_OR_REFUND_REQUEST_COMPLETE: '退款完成',
  RETURN_OR_REFUND_REQUEST_SUCCESS: '退款成功',
  RETURN_OR_REFUND_REQUEST_CANCEL: '申请被撤回',
  AWAITING_BUYER_SHIP: '等待买家寄回',
  BUYER_SHIPPED_ITEM: '买家已寄回',
};
const PAGE_SIZE = 50;
const record = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
const strOrNull = (value: unknown): value is string | null => value === null || typeof value === 'string';
const boolOrNull = (value: unknown): value is boolean | null => value === null || typeof value === 'boolean';
// 金额/数量按仓库惯例以 JSON 字符串传输（Decimal，如 "528687.0000"），与 fx/ad-daily 口径一致。
const decimalOrNull = (value: unknown): value is string | null => value === null || (typeof value === 'string' && /^-?\d+(\.\d+)?$/.test(value));
const timeOrNull = (value: unknown): value is string | null => value === null || (typeof value === 'string' && Number.isFinite(Date.parse(value)));

function decodeLine(value: unknown): value is AfterSalesLine {
  return record(value) && strOrNull(value.externalCaseLineId) && decimalOrNull(value.quantity)
    && decimalOrNull(value.refundAmount) && strOrNull(value.currency) && strOrNull(value.productName)
    && strOrNull(value.variantName) && boolOrNull(value.shouldReplenishStock);
}
function decodeCase(value: unknown): value is AfterSalesCase {
  return record(value) && typeof value.casePk === 'number' && typeof value.externalCaseId === 'string'
    && typeof value.shopPk === 'number' && typeof value.orderPk === 'number' && typeof value.orderId === 'string'
    && typeof value.caseType === 'string' && strOrNull(value.status) && strOrNull(value.reasonCode)
    && strOrNull(value.reasonText) && decimalOrNull(value.refundAmount) && strOrNull(value.currency)
    && timeOrNull(value.createdAtSource) && timeOrNull(value.updatedAtSource)
    && Array.isArray(value.lines) && value.lines.every(decodeLine);
}
function decode(value: unknown): AfterSalesPageData {
  if (!record(value) || typeof value.total !== 'number' || typeof value.limit !== 'number'
    || typeof value.offset !== 'number' || !Array.isArray(value.items) || !value.items.every(decodeCase)) {
    throw new Error('售后案例响应格式错误');
  }
  // SAFETY: 逐字段窄化已验证 items 结构与数值类型；双断言只恢复解码函数返回类型。
  return value as unknown as AfterSalesPageData;
}
function decodeStatuses(value: unknown): StatusOptions {
  if (!record(value) || !record(value.statusesByCaseType)
    || !Object.values(value.statusesByCaseType).every((list: unknown) => Array.isArray(list) && list.every((item: unknown) => typeof item === 'string'))) {
    throw new Error('售后状态选项响应格式错误');
  }
  // SAFETY: statusesByCaseType 的值已逐项验证为 string[]；断言仅恢复返回类型。
  return value as unknown as StatusOptions;
}
const time = (iso: string | null) => iso ? new Date(iso).toLocaleString('zh-CN', { hour12: false }) : '—';
const typeLabel = (caseType: string) => CASE_TYPE_LABELS[caseType] ?? caseType;
const statusLabel = (status: string | null) => status ? (STATUS_LABELS[status] ?? status) : '—';
const money = (amount: string | null, currency: string | null) => amount == null ? '—'
  : new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 }).format(Number(amount)) + (currency ? ` ${currency}` : '');
const linesSummary = (lines: AfterSalesLine[]) => lines.length === 0 ? '—'
  : lines.map((line) => [line.productName ?? '未知商品', line.variantName, line.quantity != null ? `×${Number(line.quantity)}` : null].filter(Boolean).join(' ')).join('；');

export default function AfterSales({ bootstrap }: PageProps) {
  const [offset, setOffset] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [caseType, setCaseType] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [reasonDraft, setReasonDraft] = useState('');
  const [orderDraft, setOrderDraft] = useState('');
  const [reasonSearch, setReasonSearch] = useState('');
  const [orderSearch, setOrderSearch] = useState('');
  const [options, setOptions] = useState<StatusOptions>();
  const [state, setState] = useState<{ loading: boolean; data?: AfterSalesPageData; error?: string; blocked?: boolean }>({ loading: true });

  const query = useMemo(() => {
    const params = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
    if (caseType) params.set('caseType', caseType);
    if (statusFilter) params.set('status', statusFilter);
    if (reasonSearch) params.set('reasonSearch', reasonSearch);
    if (orderSearch) params.set('orderIdSearch', orderSearch);
    return '/v2/after-sales/cases?' + params.toString();
  }, [offset, caseType, statusFilter, reasonSearch, orderSearch]);

  useEffect(() => {
    const controller = new AbortController(); let current = true;
    requestJson<unknown>(bootstrap.rootPath, '/v2/after-sales/statuses', { signal: controller.signal })
      .then(({ data }) => { const decoded = decodeStatuses(data); if (current) setOptions(decoded); })
      .catch(() => {});
    return () => { current = false; controller.abort(); };
  }, [bootstrap.rootPath]);

  useEffect(() => {
    const controller = new AbortController(); let current = true; let stopDelay: (() => void) | undefined;
    setState({ loading: true });
    requestJson<unknown>(bootstrap.rootPath, query, { signal: controller.signal })
      .then(({ data }) => { const decoded = decode(data); if (current) setState({ loading: false, data: decoded }); })
      .catch((error: unknown) => {
        if (!current) return;
        const delay = error instanceof ApiError ? (error.retryAfter ?? 0) * 1000 : 0;
        const message = error instanceof ApiError ? `售后案例加载失败（HTTP ${error.status}）${error.requestId ? ` · 请求 ${error.requestId}` : ''}`
          : error instanceof Error && error.message === '售后案例响应格式错误' ? error.message : '加载失败，请检查网络';
        setState({ loading: false, error: message, blocked: delay > 0 });
        if (delay > 0) stopDelay = scheduleReadDelay(() => { if (current) setState((previous) => ({ ...previous, blocked: false })); }, delay);
      });
    return () => { current = false; controller.abort(); stopDelay?.(); };
  }, [bootstrap.rootPath, query, refresh]);

  const resetPage = () => setOffset(0);
  const applySearch = () => { resetPage(); setReasonSearch(reasonDraft.trim()); setOrderSearch(orderDraft.trim()); };
  const statusOptions = caseType ? (options?.statusesByCaseType[caseType] ?? []) : Object.values(options?.statusesByCaseType ?? {}).flat();
  const rows = state.data;

  return <div className="erp-page">
    <PageIntro eyebrow="AFTER SALES" title="售后管理" description="TikTok 退货退款、仅退款与订单取消案例列表（含售后原因），按创建时间倒序。数据每 15 分钟同步。" />
    <div className="erp-toolbar" role="search" aria-label="售后案例筛选">
      <label>类型
        <select value={caseType} onChange={(event) => { setCaseType(event.target.value); setStatusFilter(''); resetPage(); }}>
          <option value="">全部类型</option>
          {Object.entries(CASE_TYPE_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      <label>状态
        <select value={statusFilter} onChange={(event) => { setStatusFilter(event.target.value); resetPage(); }}>
          <option value="">全部状态</option>
          {[...new Set(statusOptions)].map((status) => <option key={status} value={status}>{statusLabel(status)}</option>)}
        </select>
      </label>
      <label>原因
        <input type="search" value={reasonDraft} placeholder="按原因文本搜索" onChange={(event) => setReasonDraft(event.target.value)} />
      </label>
      <label>订单号
        <input type="search" value={orderDraft} placeholder="按订单号搜索" onChange={(event) => setOrderDraft(event.target.value)} />
      </label>
      <Button onPress={applySearch}>应用筛选</Button>
      <Button isDisabled={state.blocked} onPress={() => setRefresh((value) => value + 1)}>刷新</Button>
    </div>
    {state.loading && <p role="status">加载售后案例中…</p>}
    {state.error && <Alert status="danger"><Alert.Content><Alert.Title>售后案例不可用</Alert.Title><Alert.Description>{state.error}</Alert.Description><Button isDisabled={state.blocked} onPress={() => setRefresh((value) => value + 1)}>重试加载</Button></Alert.Content></Alert>}
    {rows && <section className="min-w-0 space-y-2">
      <h2>售后案例（共 {rows.total} 条）</h2>
      <Table variant="secondary" className="erp-table"><Table.ScrollContainer className="erp-table-scroll" role="region" aria-label="数据表格横向滚动区域" tabIndex={0}><Table.Content className="erp-table-content" aria-label="售后案例">
        <Table.Header className="erp-table-head">
          <Table.Column className="erp-table-column" isRowHeader>售后编号</Table.Column>
          <Table.Column className="erp-table-column">类型</Table.Column>
          <Table.Column className="erp-table-column">状态</Table.Column>
          <Table.Column className="erp-table-column">售后原因</Table.Column>
          <Table.Column className="erp-table-column">商品明细</Table.Column>
          <Table.Column className="erp-table-column">退款金额</Table.Column>
          <Table.Column className="erp-table-column">订单号</Table.Column>
          <Table.Column className="erp-table-column">创建时间</Table.Column>
        </Table.Header>
        <Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">暂无售后案例</div>}>{rows.items.map((item) => <Table.Row className="erp-table-row" key={item.casePk} id={String(item.casePk)}>
          <Table.Cell className="erp-table-cell"><span className="break-all">{item.externalCaseId}</span></Table.Cell>
          <Table.Cell className="erp-table-cell">{typeLabel(item.caseType)}</Table.Cell>
          <Table.Cell className="erp-table-cell">{statusLabel(item.status)}</Table.Cell>
          <Table.Cell className="erp-table-cell">{item.reasonText ?? (item.reasonCode ?? '—')}</Table.Cell>
          <Table.Cell className="erp-table-cell">{linesSummary(item.lines)}</Table.Cell>
          <Table.Cell className="erp-table-cell">{money(item.refundAmount, item.currency)}</Table.Cell>
          <Table.Cell className="erp-table-cell"><span className="break-all">{item.orderId}</span></Table.Cell>
          <Table.Cell className="erp-table-cell">{time(item.createdAtSource)}</Table.Cell>
        </Table.Row>)}</Table.Body>
      </Table.Content></Table.ScrollContainer></Table>
      <OffsetPagination label="售后案例分页" offset={rows.offset} pageSize={rows.limit} total={rows.total}
        disabled={state.loading} onPage={setOffset} />
    </section>}
  </div>;
}

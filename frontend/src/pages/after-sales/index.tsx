import { ReadToast } from '../../shared/read-toast';
import { NoticeToast } from '../../shared/notice-toast';
import PageIntro from '../../shared/PageIntro';
import OffsetPagination from '../../shared/OffsetPagination';
import { useEffect, useMemo, useState } from 'react';
import { Button, Modal, Table } from '@heroui/react';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import { ApiError, requestJson, scheduleReadDelay } from '../../shared/api/client';
import type { PageProps } from '../../shared/contracts';

interface AfterSalesLine {
  externalCaseLineId: string | null; quantity: string | null; refundAmount: string | null;
  currency: string | null; productName: string | null; variantName: string | null;
  shouldReplenishStock: boolean | null; spuId: string | null; imageUrl: string | null;
}
interface AfterSalesCase {
  casePk: number; externalCaseId: string; shopPk: number; orderPk: number; orderId: string;
  caseType: string; status: string | null; reasonCode: string | null; reasonText: string | null;
  reasonLabelZh: string | null;
  refundAmount: string | null; currency: string | null;
  createdAtSource: string | null; updatedAtSource: string | null;
  handledAt: string | null; handledBy: string | null; lines: AfterSalesLine[];
}
interface AfterSalesPageData { items: AfterSalesCase[]; total: number; limit: number; offset: number }
interface StatusOptions { statusesByCaseType: Record<string, string[]> }

const CASE_TYPE_LABELS: Record<string, string> = {
  CANCEL: '订单取消', REFUND_ONLY: '仅退款', RETURN_AND_REFUND: '退货退款',
};
const CASE_TYPE_FILTER_OPTIONS: { value: string; label: string }[] = [
  { value: '', label: '全部' },
  { value: 'REFUND_ONLY', label:'仅退款' },
  { value: 'CANCEL', label: '只看取消' },
  { value: 'RETURN_AND_REFUND', label: '只看退货' },
];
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
    && strOrNull(value.variantName) && boolOrNull(value.shouldReplenishStock)
    && strOrNull(value.spuId) && strOrNull(value.imageUrl);
}
function decodeCase(value: unknown): value is AfterSalesCase {
  return record(value) && typeof value.casePk === 'number' && typeof value.externalCaseId === 'string'
    && typeof value.shopPk === 'number' && typeof value.orderPk === 'number' && typeof value.orderId === 'string'
    && typeof value.caseType === 'string' && strOrNull(value.status) && strOrNull(value.reasonCode)
    && strOrNull(value.reasonText) && strOrNull(value.reasonLabelZh) && decimalOrNull(value.refundAmount) && strOrNull(value.currency)
    && timeOrNull(value.createdAtSource) && timeOrNull(value.updatedAtSource)
    && timeOrNull(value.handledAt) && strOrNull(value.handledBy)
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
// 售后原因：已配置中文转译（运行配置 after_sales.reason_labels.v1）时主行展示中文标签、
// 次行小字展示英文 reason code；未收录的码回退展示英文原文。
const reasonCell = (item: AfterSalesCase) => item.reasonLabelZh
  ? <span>{item.reasonLabelZh}{item.reasonCode && <><br /><span className="text-xs text-muted break-all">{item.reasonCode}</span></>}</span>
  : <span>{item.reasonText ?? (item.reasonCode ?? '—')}</span>;
const money = (amount: string | null, currency: string | null) => amount == null ? '—'
  : new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 }).format(Number(amount)) + (currency ? ` ${currency}` : '');
// 商品名称按需求不再展示（文本过长挤占列宽）；图片 alt 仍用名称做无障碍标注。
const lineTitle = (line: AfterSalesLine) =>
  [line.variantName, line.quantity != null ? `×${Number(line.quantity)}` : null].filter(Boolean).join(' ') || '—';

export function Cases({ bootstrap,extra,revision=0 }: PageProps & {extra:string;revision?:number}) {
  const [pagination, setPagination] = useState({ extra, offset: 0 });
  const offset = pagination.extra === extra ? pagination.offset : 0;
  if (pagination.extra !== extra) setPagination({ extra, offset: 0 });
  const setOffset = (offset: number) => setPagination({ extra, offset });
  const [refresh, setRefresh] = useState(0);
  const [caseType, setCaseType] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [handledFilter, setHandledFilter] = useState('');
  const [reasonDraft, setReasonDraft] = useState('');
  const [orderDraft, setOrderDraft] = useState(new URLSearchParams(location.search).get('orderLookup')||'');
  const [reasonSearch, setReasonSearch] = useState('');
  const [orderSearch, setOrderSearch] = useState(orderDraft);
  const [options, setOptions] = useState<StatusOptions>();
  const [image, setImage] = useState<string>();
  const [brokenImages, setBrokenImages] = useState<Record<string, boolean>>({});
  const [state, setState] = useState<{ loading: boolean; data?: AfterSalesPageData; error?: string; blocked?: boolean }>({ loading: true });
  const [marking, setMarking] = useState<number | null>(null);
  const [markError, setMarkError] = useState<string>();

  const query = useMemo(() => {
    const params = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
    new URLSearchParams(extra).forEach((v,k)=>{ params.set(k,v); });
    if (caseType) params.set('caseType', caseType);
    if (statusFilter) params.set('status', statusFilter);
    if (handledFilter) params.set('handled', handledFilter);
    if (reasonSearch) params.set('reasonSearch', reasonSearch);
    if (orderSearch) params.set('orderIdSearch', orderSearch);
    return '/v2/after-sales/cases?' + params.toString();
  }, [extra, offset, caseType, statusFilter, handledFilter, reasonSearch, orderSearch]);

  useEffect(() => {
    const controller = new AbortController(); let current = true;
    requestJson<unknown>(bootstrap.rootPath, '/v2/after-sales/statuses', { signal: controller.signal })
      .then(({ data }) => { const decoded = decodeStatuses(data); if (current) setOptions(decoded); })
      .catch(() => {});
    return () => { current = false; controller.abort(); };
  }, [bootstrap.rootPath]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: refresh 与 revision 是手动刷新和重试计数，变化时需要重新拉取售后案例，函数体内不引用它们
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
  }, [bootstrap.rootPath, query, refresh,revision]);

  const resetPage = () => setOffset(0);
  const applySearch = () => { resetPage(); setReasonSearch(reasonDraft.trim()); setOrderSearch(orderDraft.trim()); };
  // 已处理标注为服务端事实：写成功后以响应值局部更新该行，不自行推导时间。
  const setHandled = (item: AfterSalesCase, handled: boolean) => {
    setMarking(item.casePk); setMarkError(undefined);
    requestJson<unknown>(bootstrap.rootPath, `/v2/after-sales/cases/${item.casePk}/handled`,
      { method: 'POST', body: JSON.stringify({ handled }) })
      .then(({ data }) => {
        if (!record(data) || !timeOrNull(data.handledAt) || !strOrNull(data.handledBy)) throw new Error('标记响应格式错误');
        if (handledFilter) {
          if (state.data?.items.length === 1 && offset > 0) setOffset(Math.max(0, offset - PAGE_SIZE));
          setRefresh((value) => value + 1);
          return;
        }
        setState((previous) => previous.data ? { ...previous, data: { ...previous.data, items: previous.data.items.map((row) => row.casePk === item.casePk ? { ...row, handledAt: data.handledAt as string | null, handledBy: data.handledBy as string | null } : row) } } : previous);
      })
      .catch((error: unknown) => {
        setMarkError(error instanceof ApiError ? `标记已处理失败（HTTP ${error.status}）${error.requestId ? ` · 请求 ${error.requestId}` : ''}` : '标记失败，请检查网络');
      })
      .finally(() => setMarking(null));
  };
  const statusOptions = caseType ? (options?.statusesByCaseType[caseType] ?? []) : Object.values(options?.statusesByCaseType ?? {}).flat();
  const rows = state.data;

  return <div className="erp-page">
    <PageIntro eyebrow="售后" title="售后明细" description="TikTok 退货退款、仅退款与订单取消案例列表（含售后原因），按创建时间倒序。数据每 15 分钟同步。" />
    <form onSubmit={(event) => { event.preventDefault(); applySearch(); }} className="erp-filters" aria-label="售后案例筛选">
      <label>类型
        <select className="erp-select" value={caseType} onChange={(event) => { setCaseType(event.target.value); setStatusFilter(''); resetPage(); }}>
          {CASE_TYPE_FILTER_OPTIONS.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      <label>状态
        <select className="erp-select" value={statusFilter} onChange={(event) => { setStatusFilter(event.target.value); resetPage(); }}>
          <option value="">全部状态</option>
          {[...new Set(statusOptions)].map((status) => <option key={status} value={status}>{statusLabel(status)}</option>)}
        </select>
      </label>
      <label>处理
        <select value={handledFilter} onChange={(event) => { setHandledFilter(event.target.value); resetPage(); }}>
          <option value="">全部</option>
          <option value="false">未处理</option>
          <option value="true">已处理</option>
        </select>
      </label>
      <label>原因
        <input className="erp-field-search" type="search" value={reasonDraft} placeholder="按原因文本搜索" onChange={(event) => setReasonDraft(event.target.value)} />
      </label>
      <label>订单号
        <input className="erp-field-search" type="search" value={orderDraft} placeholder="按订单号搜索" onChange={(event) => setOrderDraft(event.target.value)} />
      </label>
      <Button type="submit">应用筛选</Button>
      <Button type="button" isDisabled={state.blocked} onPress={() => setRefresh((value) => value + 1)}>刷新</Button>
    </form>
    <ReadToast loading={state.loading} title="加载售后案例中…" />
    <ReadToast title="售后案例不可用" error={state.error} blocked={state.blocked} retry={() => setRefresh((value) => value + 1)} retryLabel="重试加载" />
    <NoticeToast source="after-sales-mark" title={markError ? '处理状态更新失败' : ''} description={markError} tone="danger" timeout={0} />
    {rows && <section className="min-w-0 space-y-2">
      <h2>售后案例（共 {rows.total} 条）</h2>
      <VirtualizedTable variant="secondary" className="erp-table" aria-label="售后案例" contentClassName="erp-table-content min-w-[101rem]" scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': '数据表格横向滚动区域', tabIndex: 0 }}>
        <Table.Header className="erp-table-head">
          <Table.Column className="erp-table-column" isRowHeader minWidth={196}>售后编号</Table.Column>
          <Table.Column className="erp-table-column" minWidth={148}>类型</Table.Column>
          <Table.Column className="erp-table-column" minWidth={124}>状态</Table.Column>
          <Table.Column className="erp-table-column" minWidth={240}>售后原因</Table.Column>
          <Table.Column className="erp-table-column" minWidth={264}>商品明细</Table.Column>
          <Table.Column className="erp-table-column" minWidth={128}>退款金额</Table.Column>
          <Table.Column className="erp-table-column" minWidth={188}>订单号</Table.Column>
          <Table.Column className="erp-table-column" minWidth={180}>创建时间</Table.Column>
          <Table.Column className="erp-table-column" minWidth={136}>处理状态</Table.Column>
        </Table.Header>
        <Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">暂无售后案例</div>}>{rows.items.map((item) => <Table.Row className="erp-table-row" key={item.casePk} id={String(item.casePk)}>
          <Table.Cell className="erp-table-cell"><span className="break-all">{item.externalCaseId}</span></Table.Cell>
          <Table.Cell className="erp-table-cell">{item.shopPk} · <span>{typeLabel(item.caseType)}</span></Table.Cell>
          <Table.Cell className="erp-table-cell">{statusLabel(item.status)}</Table.Cell>
          <Table.Cell className="erp-table-cell">{reasonCell(item)}</Table.Cell>
          <Table.Cell className="erp-table-cell">{item.lines.length === 0 ? '—' : <div className="space-y-2">{item.lines.map((line, index) => {
            const lineImage = line.imageUrl && !brokenImages[line.imageUrl] ? line.imageUrl : null;
            return <div key={line.externalCaseLineId ?? index} className="flex items-center gap-2">
              {lineImage
                ? <Button className="erp-table-action" variant="ghost" aria-label={`放大图片${line.spuId ? ` SPU ${line.spuId}` : ''}`} onPress={() => setImage(lineImage)}><img loading="lazy" decoding="async" width={48} height={48} src={lineImage} alt={`${line.productName ?? '商品'} 主图`} className="h-12 w-12 object-contain" onError={() => setBrokenImages((previous) => ({ ...previous, [lineImage]: true }))} /></Button>
                : <span>暂无图片</span>}
              <div className="min-w-0">
                <p>{lineTitle(line)}</p>
                {line.spuId && <p>SPU {line.spuId}</p>}
              </div>
            </div>;
          })}</div>}</Table.Cell>
          <Table.Cell className="erp-table-cell">{money(item.refundAmount, item.currency)}</Table.Cell>
          <Table.Cell className="erp-table-cell"><span className="break-all">{item.orderId}</span></Table.Cell>
          <Table.Cell className="erp-table-cell">{time(item.createdAtSource)}</Table.Cell>
          <Table.Cell className="erp-table-cell">{item.handledAt
            ? <span>已处理{item.handledBy ? ` · ${item.handledBy}` : ''}<br />{time(item.handledAt)}<br />
              <Button size="sm" variant="ghost" isDisabled={marking !== null} onPress={() => setHandled(item, false)}>撤销处理标记</Button></span>
            : <Button size="sm" isDisabled={marking !== null} onPress={() => setHandled(item, true)}>标记已处理</Button>}</Table.Cell>
        </Table.Row>)}</Table.Body>
      </VirtualizedTable>
      <OffsetPagination label="售后案例分页" offset={rows.offset} pageSize={rows.limit} total={rows.total}
        disabled={state.loading} onPage={setOffset} />
    </section>}
    <Modal.Backdrop isOpen={image !== undefined} onOpenChange={(open) => { if (!open) setImage(undefined); }}><Modal.Container size="lg"><Modal.Dialog><Modal.CloseTrigger aria-label="关闭图片" /><Modal.Header><Modal.Heading>商品图片</Modal.Heading></Modal.Header><Modal.Body>{image && <img src={image} alt="商品主图放大" className="max-h-[70vh] max-w-full object-contain" />}</Modal.Body></Modal.Dialog></Modal.Container></Modal.Backdrop>
  </div>;
}

export {default} from "./Workspace";

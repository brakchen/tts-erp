import PageIntro from '../../shared/PageIntro';
import { useEffect, useState } from 'react';
import { Alert, Button, Table } from '@heroui/react';
import { ApiError, requestJson, scheduleReadDelay } from '../../shared/api/client';
import type { PageProps } from '../../shared/contracts';

interface RefundRecord {
  orderNo: string; returned: boolean; source: 'hook' | 'manual';
  createdBy: string; createdAt: string; updatedAt: string;
}
const record = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
const timestamp = (value: unknown): value is string => typeof value === 'string' && Number.isFinite(Date.parse(value));
function decode(value: unknown): RefundRecord[] {
  // /v2/buy-assistant/* 使用 {code, message, requestId, data} 信封
  if (!record(value) || value.code !== 0 || !record(value.data)) throw new Error('退款记录响应格式错误');
  const records = value.data.records;
  if (!Array.isArray(records) || !records.every((row: unknown) =>
    record(row) && typeof row.orderNo === 'string' && row.orderNo.length > 0 && typeof row.returned === 'boolean' &&
    (row.source === 'hook' || row.source === 'manual') && typeof row.createdBy === 'string' &&
    timestamp(row.createdAt) && timestamp(row.updatedAt))) throw new Error('退款记录响应格式错误');
  return records as unknown as RefundRecord[];
}
const time = (iso: string) => new Date(iso).toLocaleString('zh-CN', { hour12: false });
const sourceLabel = (source: RefundRecord['source']) => (source === 'hook' ? '自动记录' : '手工添加');

export default function BuyAssistantRefunds({ bootstrap }: PageProps) {
  const [refresh, setRefresh] = useState(0);
  const [state, setState] = useState<{ loading: boolean; data?: RefundRecord[]; error?: string; blocked?: boolean }>({ loading: true });
  useEffect(() => {
    const controller = new AbortController(); let current = true; let stopDelay: (() => void) | undefined;
    setState({ loading: true });
    requestJson<unknown>(bootstrap.rootPath, '/v2/buy-assistant/refunds?limit=5000', { signal: controller.signal })
      .then(({ data }) => { const decoded = decode(data); if (current) setState({ loading: false, data: decoded }); })
      .catch((error: unknown) => {
        if (!current) return;
        const delay = error instanceof ApiError ? (error.retryAfter ?? 0) * 1000 : 0;
        const message = error instanceof ApiError ? `退款记录加载失败（HTTP ${error.status}）${error.requestId ? ` · 请求 ${error.requestId}` : ''}`
          : error instanceof Error && error.message === '退款记录响应格式错误' ? error.message : '加载失败，请检查网络';
        setState({ loading: false, error: message, blocked: delay > 0 });
        if (delay > 0) stopDelay = scheduleReadDelay(() => { if (current) setState((previous) => ({ ...previous, blocked: false })); }, delay);
      });
    return () => { current = false; controller.abort(); stopDelay?.(); };
  }, [bootstrap.rootPath, refresh]);
  const rows = state.data;
  return <div className="erp-page">
    <PageIntro eyebrow="BUY ASSISTANT" title="退款记录台账" description="buy-assistant 插件「退款管理」上报的退款订单，按订单号去重，全站共享。" />
    <div className="erp-toolbar"><Button isDisabled={state.blocked} onPress={() => setRefresh((value) => value + 1)}>刷新记录</Button>
    <p>按创建时间倒序，最多展示最近 5000 条。「自动记录」来自插件点「取消出货信息」。</p></div>
    {state.loading && <p role="status">加载退款记录中…</p>}
    {state.error && <Alert status="danger"><Alert.Content><Alert.Title>退款记录不可用</Alert.Title><Alert.Description>{state.error}</Alert.Description><Button isDisabled={state.blocked} onPress={() => setRefresh((value) => value + 1)}>重试加载</Button></Alert.Content></Alert>}
    {rows && <section className="erp-panel min-w-0 space-y-2"><h2>退款记录（{rows.length} 条）</h2>
      <Table variant="secondary" className="erp-table"><Table.ScrollContainer className="erp-table-scroll" role="region" aria-label="数据表格横向滚动区域" tabIndex={0}><Table.Content className="erp-table-content" aria-label="退款记录">
        <Table.Header className="erp-table-head"><Table.Column className="erp-table-column" isRowHeader>订单号</Table.Column><Table.Column className="erp-table-column">状态</Table.Column><Table.Column className="erp-table-column">来源</Table.Column><Table.Column className="erp-table-column">创建者</Table.Column><Table.Column className="erp-table-column">创建时间</Table.Column><Table.Column className="erp-table-column">更新时间</Table.Column></Table.Header>
        <Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">暂无退款记录</div>}>{rows.map((row) => <Table.Row className="erp-table-row" key={row.orderNo} id={row.orderNo}>
          <Table.Cell className="erp-table-cell"><span className="break-all">{row.orderNo}</span></Table.Cell>
          <Table.Cell className="erp-table-cell">{row.returned ? '已退货' : '未退货'}</Table.Cell>
          <Table.Cell className="erp-table-cell">{sourceLabel(row.source)}</Table.Cell>
          <Table.Cell className="erp-table-cell"><span className="break-all">{row.createdBy || '—'}</span></Table.Cell>
          <Table.Cell className="erp-table-cell">{time(row.createdAt)}</Table.Cell>
          <Table.Cell className="erp-table-cell">{time(row.updatedAt)}</Table.Cell>
        </Table.Row>)}</Table.Body>
      </Table.Content></Table.ScrollContainer></Table>
    </section>}
  </div>;
}

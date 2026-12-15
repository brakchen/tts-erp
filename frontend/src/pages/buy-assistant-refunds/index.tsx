import { ReadToast } from '../../shared/read-toast';
import OffsetPagination from '../../shared/OffsetPagination';
import { useOperationToast } from '../../shared/operation-toast';
import './refunds.css';
import PageIntro from '../../shared/PageIntro';
import { useEffect, useRef, useState } from 'react';
import { Button, Input, Table } from '@heroui/react';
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
const PAGE_SIZE = 20;
const formatter = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', dateStyle: 'short', timeStyle: 'medium',
});
const time = (iso: string) => formatter.format(new Date(iso));
const sourceLabel = (source: RefundRecord['source']) => (source === 'hook' ? '自动记录' : '手工添加');

export default function BuyAssistantRefunds({ bootstrap }: PageProps) {
  const panel = useRef<HTMLElement>(null);
  const feedback = useOperationToast();
  const [query, setQuery] = useState('');
  const [status, setStatus] = useState('全部');
  const [source, setSource] = useState('');
  const [offset, setOffset] = useState(0);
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
  const keyword = query.trim().toLowerCase();
  const rows = state.data?.filter((row) =>
    (!keyword || row.orderNo.toLowerCase().includes(keyword) || row.createdBy.toLowerCase().includes(keyword)) &&
    (status === '全部' || row.returned === (status === '已退货')) &&
    (!source || source === row.source));
  const filtered = Boolean(keyword || source || status !== '全部');
  function reset() {
    setQuery('');
    setStatus('全部');
    setSource('');
    setOffset(0);
  }
  function reload() {
    setOffset(0);
    setRefresh((value) => value + 1);
  }
  async function copy(orderNo: string) {
    try {
      await navigator.clipboard.writeText(orderNo);
      feedback.success('已复制订单号');
    } catch {
      feedback.failure('复制失败，请选中订单号手动复制');
    }
  }

  return <div className="erp-page refund-ledger">
    <PageIntro eyebrow="采购助手 / 插件上报" title="1688 退款同步"
      description="按创建时间倒序展示最近 5000 条记录。退货标记由插件上报，退款是否到账请在 1688 核对。">
      <Button isDisabled={state.loading || state.blocked} onPress={reload}>刷新记录</Button>
    </PageIntro>
    <ReadToast loading={state.loading} title="加载退款记录中…" />
    <ReadToast title="退款记录不可用" error={state.error} blocked={state.blocked} retry={reload} retryLabel="重试加载" />
    <section ref={panel} className="erp-panel refund-panel" aria-label="退款记录查询">
      <div className="erp-toolbar">
        <div className="refund-switch" role="group" aria-label="退货状态">
          {['全部', '未退货', '已退货'].map((item) =>
            <Button key={item} size="sm" variant="ghost" aria-pressed={status === item}
              onPress={() => { setStatus(item); setOffset(0); }}>{item}</Button>)}
        </div>
        <Input type="search" className="refund-query" aria-label="搜索订单号或创建者"
          placeholder="输入订单号或创建者" value={query}
          onChange={(event) => { setQuery(event.target.value); setOffset(0); }} />
        <select className="erp-select erp-select-inline" aria-label="记录来源" value={source}
          onChange={(event) => { setSource(event.target.value); setOffset(0); }}>
          <option value="">全部来源</option>
          <option value="hook">自动记录</option>
          <option value="manual">手工添加</option>
        </select>
        <Button size="sm" variant="ghost" isDisabled={!query && !filtered} onPress={reset}>重置</Button>
      </div>
      {rows && <>
        <div className="refund-summary">
          <h3 aria-live="polite">{filtered ? '匹配记录' : '退款记录'}（{rows.length} 条）</h3>
          <span>北京时间 · 自动记录来自「取消出货信息」</span>
        </div>
        {rows.length === 0 ? <div className="erp-table-empty">
          {state.data?.length ? <>没有匹配的记录<Button size="sm" variant="secondary" onPress={reset}>清除筛选</Button></> : '暂无退款记录'}
        </div> : <>
          <Table variant="secondary" className="erp-table">
            <Table.ScrollContainer className="erp-table-scroll" role="region" aria-label="数据表格横向滚动区域" tabIndex={0}>
              <Table.Content className="erp-table-content" aria-label="退款记录">
                <Table.Header className="erp-table-head">
                  <Table.Column className="erp-table-column" isRowHeader>订单号</Table.Column>
                  <Table.Column className="erp-table-column">退货状态</Table.Column>
                  <Table.Column className="erp-table-column">来源 / 创建者</Table.Column>
                  <Table.Column className="erp-table-column">创建时间</Table.Column>
                  <Table.Column className="erp-table-column">更新时间</Table.Column>
                </Table.Header>
                <Table.Body className="erp-table-body">
                  {rows.slice(offset, offset + PAGE_SIZE).map((row) =>
                    <Table.Row className="erp-table-row" key={row.orderNo} id={row.orderNo}>
                      <Table.Cell className="erp-table-cell">
                        <div className="refund-order">
                          <span>{row.orderNo}</span>
                          <Button size="sm" variant="ghost" aria-label={'复制订单号 ' + row.orderNo}
                            onPress={() => void copy(row.orderNo)}>复制</Button>
                        </div>
                      </Table.Cell>
                      <Table.Cell className="erp-table-cell">
                        <span className="erp-table-status" data-returned={row.returned}>{row.returned ? '已退货' : '未退货'}</span>
                      </Table.Cell>
                      <Table.Cell className="erp-table-cell">
                        <div>{sourceLabel(row.source)}</div>
                        <div className="erp-table-id">{row.createdBy || '—'}</div>
                      </Table.Cell>
                      <Table.Cell className="erp-table-cell erp-table-date"><span className="refund-caption">创建时间</span>{time(row.createdAt)}</Table.Cell>
                      <Table.Cell className="erp-table-cell erp-table-date"><span className="refund-caption">更新时间</span>{time(row.updatedAt)}</Table.Cell>
                    </Table.Row>)}
                </Table.Body>
              </Table.Content>
            </Table.ScrollContainer>
          </Table>
          {rows.length > PAGE_SIZE && <OffsetPagination label="退款记录分页" offset={offset} pageSize={PAGE_SIZE}
            total={rows.length} onPage={(next) => { setOffset(next); panel.current?.scrollIntoView?.(); }} />}
        </>}
      </>}
    </section>
  </div>;
}

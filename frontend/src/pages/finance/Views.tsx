import { Button, Table, Checkbox, Label, ListBox, Select } from '@heroui/react';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import { useId, useMemo, type ReactNode } from 'react';
import ReactEChartsCore from 'echarts-for-react/lib/core';
import * as echarts from 'echarts/core';
import { BarChart } from 'echarts/charts';
import { DataZoomComponent, GridComponent, LegendComponent, TooltipComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import { amount, dateTime, day, label, type Query, type Resources } from './api';
import type * as F from './contracts';
import { buildTrendOption, trendDisplay, trendName, TREND_SERIES, type TrendKey } from './trend-option';

echarts.use([BarChart, GridComponent, LegendComponent, TooltipComponent, DataZoomComponent, CanvasRenderer]);
export type Tab = 'overview' | 'payouts' | 'statements' | 'orders' | 'transactions' | 'components';
export type Entity = 'payout' | 'statement' | 'transaction' | 'order' | 'lookup';
export type Open = (k: Entity, q: Query) => void;
export type Go = (t: Tab, q: Query, range?: Query) => void;
export type Enter = (scope: F.FinanceScope, tab: Tab, filters?: Query) => void;
export const tabs: Record<Tab, string> = {
  overview: '财务概览',
  payouts: '打款',
  statements: '账单',
  orders: '订单结算',
  transactions: '交易流水',
  components: '费用分析',
};
export const mismatch = {
  check: 'AMOUNT_MISMATCH',
  sort: 'absDelta',
  direction: 'desc',
  currency_basis: 'SETTLEMENT',
};
export const paid = { status: 'PAID', currency_basis: 'PAYMENT' };
type Sorting = { query: Query; update: (patch: Query) => void };
const sortFields: Record<string, string> = {
  付款时间: 'paidAt', 结算金额: 'settlementAmount', 差额: 'delta',
  出账日: 'statementTime', 结算净额: 'net', 净额: 'net', 所选分项: 'selectedAmount',
  下单日: 'orderTime', 已付净额: 'paidNet', 处理中净额: 'processingNet',
  金额项: 'sourceOrder', 已付款: 'paid', 处理中: 'processing', 非零笔数: 'nonzeroCount',
};

function SortButton({ title, field, sorting }: { title: string; field: string; sorting: Sorting }) {
  const { query, update } = sorting;
  const initial = field === 'sourceOrder' ? 'asc' : 'desc';
  const current = query.sort === field ? query.direction || initial : '';
  const next = !current ? initial : current === initial ? (initial === 'asc' ? 'desc' : 'asc') : '';
  const action = next === 'asc' ? '升序' : next ? '降序' : '恢复默认排序';
  const name = field === 'sourceOrder' ? '金额项（字典顺序）' : title;
  return (
    <button
      type="button"
      className="fc-sort"
      data-sort-field={field}
      aria-pressed={!!current}
      aria-label={name + (current ? (current === 'asc' ? '，当前升序' : '，当前降序') : '') + '，点击' + action}
      title={name + ' · 点击' + action}
      onClick={() => update({ sort: next ? field : '', direction: next })}
    >
      {title}<span aria-hidden="true">{current === 'asc' ? '↑' : current ? '↓' : '↕'}</span>
    </button>
  );
}

// 虚拟化表格按 1fr 均分列宽；按生产实测的内容宽度给每列最小宽度，避免单号、金额与时间在词中间折断或表头溢出。
const columnMinWidths: Record<string, number> = {
  打款号: 184, 店铺: 176, 付款时间: 168, 平台状态: 76, 实际打款: 112, 账单合计: 112, 结算金额: 112,
  已打款: 120, 账单结算额: 120, 打款差额: 80, 不符笔数: 80,
  核对: 60, 关联账单: 88, 账单号: 184, 出账日: 108, 结算净额: 112, 付款状态: 76, 关联: 88, 明细核对: 80,
  订单号: 176, 下单日: 108, 已付净额: 96, 处理中净额: 108, 笔数: 52, 状态: 72, 交易号: 184, 类型: 56,
  关联订单: 176, 所选分项: 120, 净额: 100, 公式项: 116, 已付款: 124, 处理中: 112, 其他: 52, 金额项: 140,
  字段码: 308, 分类: 84, 非零笔数: 96, 单号: 184, 日期: 108, 原币: 60, 收入: 112, 费用: 112,
  调整: 112, 公式差: 112, 分项: 160, 角色: 124, 金额: 120, 已付款部分: 144, 处理中部分: 144, 当前已付净额: 144,
};
function columnMinWidth(titles: string, title: string) {
  if (title === '差额') return titles.startsWith('打款号|') ? 152 : 72;
  return columnMinWidths[title];
}
export function Grid({ titles, rows, rowKeys, sorting }: { titles: string; rows: ReactNode[][]; rowKeys: string[]; sorting?: Sorting }) {
  const title = titles.split('|')[0] + '明细';
  const minWidth = titles.split('|').reduce((sum, item) => sum + (columnMinWidth(titles, item) ?? 0), 0) + 16;
  return rows.length ? (
    <VirtualizedTable
      variant="secondary"
      className="erp-table"
      aria-label={title}
      contentClassName="erp-table-content"
      style={{ minWidth }}
      scrollContainerProps={{ className: 'erp-table-scroll fc-scroll', role: 'region', 'aria-label': '财务表格横向滚动区域', tabIndex: 0 }}
    >
      <Table.Header>
        {titles.split('|').map((t, i) => (
          <Table.Column key={t} isRowHeader={i === 0} minWidth={columnMinWidth(titles, t)} className={i === 0 ? 'erp-table-column fc-first-col' : 'erp-table-column'}>
            {sorting && sortFields[t] ? (
              <SortButton title={t} field={sortFields[t]} sorting={sorting} />
            ) : t}
            {sorting && t === '差额' && titles.startsWith('打款号|') && (
              <SortButton title="绝对差额" field="absDelta" sorting={sorting} />
            )}
          </Table.Column>
        ))}
      </Table.Header>
      <Table.Body className="erp-table-body">
        {rows.map((row, i) => (
          <Table.Row className="erp-table-row" id={rowKeys[i] ?? String(i)} key={rowKeys[i] ?? String(i)}>
            {row.map((v, j) => (
              <Table.Cell className={j === 0 ? 'erp-table-cell fc-first-col' : 'erp-table-cell'} key={titles.split('|')[j]}>
                {v}
              </Table.Cell>
            ))}
          </Table.Row>
        ))}
      </Table.Body>
    </VirtualizedTable>
  ) : (
    <p className="fc-muted">当前条件下无记录</p>
  );
}

/** 每天的柱子跳到对应列表，并把日期锁定为当天。 */
function openDay(key: TrendKey, day: string, go: Go) {
  const range = { start: day, end: day };
  if (key === 'paidAmount') go('payouts', paid, range);
  else go('statements', {}, range);
}

// 每日趋势等价表：表头是「指标（口径）」九个字，实测 390px 视口需要 142px、桌面端需要 144px；金额列再留出余量与四位小数长金额的空间。
const trendDayMinWidth = 108;
const trendAmountMinWidth = 160;
const trendTableMinWidth = trendDayMinWidth + trendAmountMinWidth * TREND_SERIES.length + 16;
export function DailyTrend({ records, all, go }: {
  records: F.Trend[];
  all: boolean;
  go: Go;
}) {
  const days = useMemo(
    () => (all ? records.filter(({ totals }) => totals.billCount || totals.paidCount) : records),
    [records, all],
  );
  const option = useMemo(() => buildTrendOption(days, all), [days, all]);
  const tableId = useId();
  const onEvents = useMemo(
    () => ({
      click: (params: unknown) => {
        const event = params as { seriesName?: string; name?: string };
        const item = TREND_SERIES.find((candidate) => trendName(candidate) === event.seriesName);
        if (!item || !event.name) return;
        openDay(item.key, event.name, go);
      },
    }),
    [go],
  );
  if (!days.length) return <p className="fc-muted">当前条件下无记录</p>;
  return (
    <>
      <div
        className="min-w-0 w-full overflow-hidden"
        role="img"
        aria-label={`账单结算额（出账日）与平台已打款（付款日）每日趋势，共 ${days.length} 天`}
        aria-details={tableId}
      >
        <ReactEChartsCore
          echarts={echarts}
          option={option}
          opts={{ renderer: 'canvas' }}
          onEvents={onEvents}
          style={{ height: 300, width: '100%' }}
        />
      </div>
      <details className="fc-trend-table">
        <summary className="fc-muted">查看等价数据表</summary>
        <VirtualizedTable
          variant="secondary"
          className="erp-table"
          id={tableId}
          aria-label="每日趋势数据"
          contentClassName="erp-table-content"
          style={{ minWidth: trendTableMinWidth }}
          scrollContainerProps={{ className: 'erp-table-scroll fc-scroll', role: 'region', 'aria-label': '每日趋势表格滚动区域', tabIndex: 0 }}
        >
          <Table.Header className="erp-table-head">
            <Table.Column className="erp-table-column fc-first-col" isRowHeader minWidth={trendDayMinWidth}>日期</Table.Column>
            {TREND_SERIES.map((item) => (
              <Table.Column key={item.key} className="erp-table-column" minWidth={trendAmountMinWidth}>
                {trendName(item)}
              </Table.Column>
            ))}
          </Table.Header>
          <Table.Body className="erp-table-body">
            {days.map((row) => (
              <Table.Row key={row.day} id={row.day} className="erp-table-row">
                <Table.Cell className="erp-table-cell erp-table-row-heading fc-first-col">{row.day}</Table.Cell>
                {TREND_SERIES.map((item) => {
                  const text = trendDisplay(row, item);
                  const absent = row.totals[item.key] === null && !row.totals[item.count];
                  return (
                    <Table.Cell key={item.key} className="erp-table-cell">
                      {absent ? (
                        '—'
                      ) : (
                        <button
                          type="button"
                          aria-label={row.day + ' · ' + item.label + ' · ' + text}
                          onClick={() => openDay(item.key, row.day, go)}
                        >
                          {text}
                        </button>
                      )}
                    </Table.Cell>
                  );
                })}
              </Table.Row>
            ))}
          </Table.Body>
        </VirtualizedTable>
      </details>
    </>
  );
}

export function Overview({
  data,
  go,
}: {
  data: F.Overview;
  go: Go;
}) {
  const m = data.totals;
  if (!m) return <p>当前条件下无记录</p>;
  const cards: [string, F.Money | null, number, Tab, Query][] = [
    ['平台已打款', m.paidAmount, m.paidCount, 'payouts', paid],
    ['账单结算额', m.billedAmount, m.billCount, 'statements', {}],
    ['其中处理中', m.processingAmount, m.processingCount, 'statements', { status: 'PROCESSING' }],
    ['打款差额', m.signedDelta, m.mismatchCount, 'payouts', mismatch],
  ];
  const risks: [string, number, Tab, Query][] = [
    ['打款不可比', m.incomparableCount, 'payouts', { check: 'INCOMPARABLE' }],
    ['明细待核验', m.unverifiedCount, 'statements', { check: 'UNVERIFIED' }],
    ['账单明细异常', m.billIssueCount, 'statements', { check: 'BILL_ISSUE' }],
    ['已付款无编号', m.paidNoReferenceCount, 'statements', { status: 'PAID', link: 'NO_REFERENCE' }],
    ['等待匹配', m.pendingLinkCount, 'statements', { link: 'WAITING' }],
  ];
  return (
    <>
      <div className="fc-cards">
        {cards.map(([name, v, n, t, q], i) => (
          <button type="button" className={'fc-box ' + (i === 3 && n ? 'fc-warn' : '')} key={name} onClick={() => go(t, q)}>
            {name}
            <strong>{amount(v)}</strong>
            <small>
              {i === 3
                ? '不符 ' + n + ' 笔 · 绝对差额 ' + amount(m.absoluteDelta)
                : (i ? '出账日' : '付款日') + ' · ' + n + ' 笔'}
            </small>
          </button>
        ))}
      </div>
      <div className="fc-split">
        <section className="fc-box">
          <div className="fc-row">
            <h3>每日趋势{!data.meta.start && ' · 仅有记录日期'}</h3>
          </div>
          <DailyTrend records={data.days} all={!data.meta.start} go={go} />
        </section>
        <section className="fc-box">
          <h3>待核对</h3>
          {risks.map(([k, n, t, q]) => (
            <button type="button" className="fc-risk" disabled={!n} key={k} onClick={() => go(t, q)}>
              {k}
              <b>{n}{n > 0 && ' ›'}</b>
            </button>
          ))}
        </section>
      </div>
      <section className="fc-box">
        <h3>店铺对账</h3>
        <Grid
          titles="店铺|已打款|账单结算额|处理中|打款差额|不符笔数"
          rowKeys={data.byShop.map(({ shop }) => shop.shopPk)}
          rows={data.byShop.map(({ shop, totals: t }) => [
            <button type="button" key="shop" onClick={() => go('payouts', {}, { shop_pk: shop.shopPk })}>{shop.label}</button>,
            ...[t.paidAmount, t.billedAmount, t.processingAmount, t.signedDelta].map(amount),
            <button type="button" key="mismatch" disabled={!t.mismatchCount} onClick={() => go('payouts', mismatch, { shop_pk: shop.shopPk })}>
              {t.mismatchCount}{t.mismatchCount > 0 && ' · 查差异'}
            </button>,
          ])}
        />
      </section>
    </>
  );
}
export function bills(items: F.Statement[], open: Open, range?: Query, sorting?: Sorting) {
  return (
    <Grid
      sorting={sorting} titles="账单号|店铺|出账日|结算净额|付款状态|关联|明细核对|差额"
      rowKeys={items.map((b) => b.statementId)}
      rows={items.map((b) => {
        const d = day(b.statementTime);
        return [
          <button type="button" key={b.statementId} onClick={() => open('statement', { shop_pk: b.shop.shopPk, statement_id: b.statementId })}>
            {b.statementId}
          </button>,
          b.shop.label,
          d + (range?.start && (d < range.start || d > range.end) ? ' · 跨期' : ''),
          amount(b.net),
          label(b.status),
          label(b.link),
          label(b.check),
          amount(b.delta),
        ];
      })}
    />
  );
}
export function flow(items: F.Transaction[], open: Open, selected = false, sorting?: Sorting) {
  return (
    <Grid
      sorting={sorting} titles={'交易号|店铺|出账日|类型|关联订单|' + (selected ? '所选分项|' : '') + '净额|付款状态'}
      rowKeys={items.map((t) => t.transactionId)}
      rows={items.map((t) => [
        <button
          type="button"
          key={t.transactionId}
          onClick={() =>
            open('transaction', {
              shop_pk: t.shop.shopPk,
              statement_id: t.statementId,
              transaction_id: t.transactionId,
            })
          }
        >
          {t.transactionId}
        </button>,
        t.shop.label,
        day(t.statementTime),
        label(t.type),
        t.orderId || t.adjustmentOrderId || '—',
        ...(selected ? [amount(t.selectedAmount)] : []),
        amount(t.net),
        label(t.status),
      ])}
    />
  );
}
export function listing(
  data: Resources[Exclude<Tab, 'overview'>],
  open: Open,
  go: Go,
  q: Query,
  update: Sorting['update'],
  enter: Enter,
  currency: string,
) {
  const sorting = { query: q, update };
  const first = data.items[0];
  if ('totals' in data) {
    return (
      <>
        <h3>已核验范围 · 不随下方列表条件变化</h3>
        <Grid
          titles="公式项|已付款|处理中|其他"
          rowKeys={data.totals.map((c) => c.code + ':' + c.category)}
          rows={data.totals.map((c) => [c.label, amount(c.paid), amount(c.processing), amount(c.other)])}
        />
        <Grid
          sorting={sorting} titles="金额项|字段码|分类|已付款|处理中|其他|非零笔数"
          rowKeys={data.items.map((c) => c.code + ':' + c.category)}
          rows={data.items.map((c) => {
            function link(v: string | null, status = '', count = false) {
              return v === null ? (
                '—'
              ) : (
                <button
                  type="button"
                  onClick={() =>
                    go('transactions', {
                      component_code: c.code,
                      nonzero: count ? 'true' : q.nonzero || 'true',
                      sort: 'selectedAmount',
                      status,
                    })
                  }
                >
                  {count ? v : amount(v)}
                </button>
              );
            }
            return [
              c.label,
              c.code,
              c.category,
              link(c.paid, 'PAID'),
              link(c.processing, 'PROCESSING'),
              amount(c.other),
              link(String(c.nonzeroCount), '', true),
            ];
          })}
        />
      </>
    );
  }
  if (!first) return <p>当前条件下无记录</p>;
  if ('transactionId' in first) return flow(data.items as F.Transaction[], open, !!q.component_code, sorting);
  if ('statementId' in first) return bills(data.items as F.Statement[], open, undefined, sorting);
  if ('payoutId' in first)
    return (
      <Grid
        sorting={sorting} titles="打款号|店铺|付款时间|平台状态|实际打款|账单合计|结算金额|差额|核对|关联账单"
        rowKeys={(data.items as F.Payout[]).map((p) => p.payoutId)}
        rows={(data.items as F.Payout[]).map((p) => [
          <button type="button" key={p.payoutId} onClick={() => open('payout', { shop_pk: p.shop.shopPk, payout_id: p.payoutId })}>
            {p.payoutId}
          </button>,
          p.shop.label,
          dateTime(p.paidAt),
          label(p.status),
          amount(p.amount),
          amount(p.billNet),
          amount(p.settlementAmount),
          amount(p.delta),
          label(p.check),
          <button
            type="button"
            key="bills"
            disabled={!p.billCount}
            onClick={() => enter(
              {
                kind: 'payout',
                shop: p.shop,
                payoutId: p.payoutId,
                currency: p.settlementCurrency || p.currency || currency,
              },
              'statements',
            )}
          >
            {p.billCount} 张账单
          </button>,
        ])}
      />
    );
  return (
    <Grid
      sorting={sorting} titles="订单号|店铺|下单日|已付净额|处理中净额|笔数|状态"
      rowKeys={(data.items as F.Order[]).map((o) => o.orderId)}
      rows={(data.items as F.Order[]).map((o) => [
        <button
          type="button"
          key={o.orderId}
          onClick={() => open('order', { shop_pk: o.shop.shopPk, order_id: o.orderId, currency: o.currency })}
        >
          {o.orderId}
        </button>,
        o.shop.label,
        day(o.orderTime),
        amount(o.paidNet),
        amount(o.processingNet),
        o.txCount,
        label(o.status),
      ])}
    />
  );
}
export function hit(h: F.Hit, open: Open) {
  const k = h.entity.toLowerCase() as Exclude<Entity, 'lookup'>;
  open(k, {
    shop_pk: h.shop.shopPk,
    [k + '_id']: h.externalId,
    ...(k === 'transaction' ? { statement_id: h.statementId! } : {}),
    ...(k === 'order' ? { currency: h.currency! } : {}),
  });
}
export function detail(
  data: Resources[Entity],
  open: Open,
  enter: Enter,
  range: Query,
  adjust: boolean,
  toggle: () => void,
) {
  if (!('item' in data))
    return data.items.length ? (
      <Grid
        titles="单号|店铺|类型|日期|原币"
        rowKeys={data.items.map((h) => h.entity + ':' + h.shop.shopPk + ':' + h.externalId)}
        rows={data.items.map((h) => [
          <button type="button" key={h.externalId} onClick={() => hit(h, open)}>{h.externalId}</button>,
          h.shop.label,
          label(h.entity),
          day(h.occurredAt),
          h.currency,
        ])}
      />
    ) : (
      <p>当前店铺范围内未找到</p>
    );
  const item = data.item;
  const id =
    'transactionId' in item
      ? item.transactionId
      : 'statementId' in item
        ? item.statementId
        : 'payoutId' in item
          ? item.payoutId
          : item.orderId;
  const shop_pk = item.shop.shopPk;
  const formula = (
    a: F.Money | null,
    b: F.Money | null,
    c: F.Money | null,
    n: F.Money | null,
    d: F.Money | null,
  ) => <Grid titles="收入|费用|调整|净额|公式差" rowKeys={['formula']} rows={[[a, b, c, n, d].map(amount)]} />;
  let body: ReactNode;
  if ('info' in data) {
    const p = data.item,
      i = data.info;
    body = (
      <>
        <p>
          {dateTime(p.paidAt)} · {label(p.check)}
        </p>
        <Grid titles="账单合计|结算金额|差额" rowKeys={['payout']} rows={[[p.billNet, p.settlementAmount, p.delta].map(amount)]} />
        <p>实际打款 {amount(p.amount)}</p>
        <p>
          换汇前折合 {amount(i.beforeExchangeAmount)} · 平台原始汇率 {i.exchangeRate || '—'} · 预留金{' '}
          {amount(i.reserveAmount)}
        </p>
        <Button
          size="sm"
          onPress={() => enter(
            {
              kind: 'payout',
              shop: p.shop,
              payoutId: p.payoutId,
              currency: p.settlementCurrency || p.currency || range.currency,
            },
            'statements',
          )}
        >
          查看全部关联账单
        </Button>
        <h3>关联账单 · {p.openBills} 张未付款</h3>
        {bills(data.items, open, range)}
      </>
    );
  } else if ('detailNet' in data) {
    const b = data.item;
    body = (
      <>
        <p>
          出账日 {day(b.statementTime)} · 付款日 {day(data.paymentTime)} · 声明明细 {data.detailCount ?? '—'}{' '}
          笔
        </p>
        {b.aliasId && <p>已合并运费单列账单 {b.aliasId}，金额仅计一次。</p>}
        {formula(data.revenue, data.fee, data.adjustment, b.net, b.formulaDelta)}
        <p>
          {label(b.check)} · 明细合计 {amount(data.detailNet)} · 差额 {amount(b.delta)} · 公式异常或缺项{' '}
          {b.formulaIssues ?? '—'}
        </p>
        {b.payoutId && b.link === 'LINKED' ? (
          <button type="button" onClick={() => open('payout', { shop_pk, payout_id: b.payoutId! })}>
            打款 {b.payoutId} ›
          </button>
        ) : (
          label(b.link)
        )}
        <div className="fc-row">
          {([
            ['查看交易', 'transactions'],
            ['查看订单结算', 'orders'],
            ['查看费用分析', 'components'],
          ] as [string, Tab][]).map(([title, tab]) => (
            <Button
              key={tab}
              size="sm"
              variant="secondary"
              isDisabled={!b.verified}
              onPress={() => enter(
                {
                  kind: 'statement',
                  shop: b.shop,
                  payoutId: b.payoutId || undefined,
                  statementId: b.statementId,
                  currency: b.currency,
                },
                tab,
              )}
            >
              {title}
            </Button>
          ))}
        </div>
        {b.verified ? flow(data.items, open) : <p>明细待核验，暂不展示交易</p>}
      </>
    );
  } else if ('parts' in data) {
    const t = data.item,
      order = data.linkedOrderId;
    body = (
      <>
        <p>
          {label(t.type)} · 出账日 {day(t.statementTime)} · 交易日 {day(t.transactionTime)}
        </p>
        {formula(t.revenue, t.fee, t.adjustment, t.net, t.formulaDelta)}
        <button type="button" onClick={() => open('statement', { shop_pk, statement_id: t.statementId })}>
          账单 {t.statementId} ›
        </button>
        {order && (
          <button type="button" onClick={() => open('order', { shop_pk, order_id: order, currency: t.currency })}>
            订单 {order} ›
          </button>
        )}
        <Grid
          titles="分项|角色|金额"
          rowKeys={data.parts.map((c) => c.code + ':' + c.category)}
          rows={data.parts.map((c) => [c.label, label(c.role), amount(c.amount)])}
        />
      </>
    );
  } else {
    const o = data.item;
    body = (
      <>
        <p>
          下单日 {day(o.orderTime)} · 原订单 {o.txCount} 笔 · 缺失金额 {o.missingCount} 笔
        </p>
        <Grid
          titles="已付款部分|处理中部分|当前已付净额"
          rowKeys={['order']}
          rows={[[o.paidNet, o.processingNet, o.allObservedPaidNet].map(amount)]}
        />
        <p>仅含已核验的订单交易</p>
        <Toggle value={adjust} onChange={toggle} title="包含关联调整（不计入订单净额）" />
        {flow(data.items, open)}
      </>
    );
  }
  return (
    <>
      <p>
        {item.shop.label} · 人民币 CNY · {label(item.status)}{' '}
        {item.status === 'OTHER' && 'rawStatus' in item ? item.rawStatus : ''}
      </p>
      <button type="button" onClick={() => navigator.clipboard.writeText(id)}>{id} · 复制</button>
      {body}
    </>
  );
}

export function Picker({
  title,
  value,
  options,
  onChange,
  isDisabled = false,
}: {
  title: string;
  value: string;
  options: [string, string][];
  onChange: (v: string) => void;
  isDisabled?: boolean;
}) {
  return (
    <Select
      aria-label={title}
      isDisabled={isDisabled}
      value={value || '__all'}
      onChange={(k) => {
        if (typeof k === 'string') onChange(k === '__all' ? '' : k);
      }}
    >
      <Select.Trigger>
        <Select.Value className="truncate" />
        <Select.Indicator />
      </Select.Trigger>
      <Select.Popover>
        <ListBox>
          {options.map(([id, text]) => (
            <ListBox.Item key={id || '__all'} id={id || '__all'} textValue={text}>
              {text}
            </ListBox.Item>
          ))}
        </ListBox>
      </Select.Popover>
    </Select>
  );
}
export function Toggle({
  value,
  title,
  onChange,
}: {
  value: boolean;
  title: string;
  onChange: (v: boolean) => void;
}) {
  return (
    <Checkbox isSelected={value} onChange={onChange}>
      <Checkbox.Content>
        <Checkbox.Control>
          <Checkbox.Indicator />
        </Checkbox.Control>
        <Label>{title}</Label>
      </Checkbox.Content>
    </Checkbox>
  );
}

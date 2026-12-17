import { Button, Tooltip, Table, Checkbox, Label, ListBox, Select } from '@heroui/react';
import { type ReactNode } from 'react';
import { amount, dateTime, day, label, type Query, type Resources } from './api';
import type * as F from './contracts';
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

export function Grid({ titles, rows, sorting }: { titles: string; rows: ReactNode[][]; sorting?: Sorting }) {
  return rows.length ? (
    <Table variant="secondary" className="erp-table">
      <Table.ScrollContainer
        className="erp-table-scroll fc-scroll"
        role="region"
        aria-label="财务表格横向滚动区域"
        tabIndex={0}
      >
        <Table.Content className="erp-table-content" aria-label={titles.split('|')[0] + '明细'}>
          <Table.Header>
            {titles.split('|').map((t, i) => (
              <Table.Column key={t} isRowHeader={i === 0} className="erp-table-column">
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
              <Table.Row className="erp-table-row" id={String(i)} key={i}>
                {row.map((v, j) => (
                  <Table.Cell className="erp-table-cell" key={j}>
                    {v}
                  </Table.Cell>
                ))}
              </Table.Row>
            ))}
          </Table.Body>
        </Table.Content>
      </Table.ScrollContainer>
    </Table>
  ) : (
    <p className="fc-muted">当前条件下无记录</p>
  );
}
const series = [
  { key: 'billedAmount', count: 'billCount', label: '账单结算额', date: '出账日' },
  { key: 'paidAmount', count: 'paidCount', label: '平台已打款', date: '付款日' },
] as const;

export function DailyTrend({ records, all, go }: {
  records: F.Trend[];
  all: boolean;
  go: Go;
}) {
  const days = all ? records.filter(({ totals }) => totals.billCount || totals.paidCount) : records;
  if (!days.length) return <p className="fc-muted">当前条件下无记录</p>;
  const max = days.reduce((peak, { totals }) =>
    Math.max(peak, Math.abs(Number(totals.billedAmount)), Math.abs(Number(totals.paidAmount))), 0) || 1;
  const compact = all && days.length > 5;
  return (
    <div className="fc-trend-scroll">
      <div style={compact ? { minWidth: days.length * 40 } : undefined}>
        <div className={compact ? 'fc-bars fc-compact' : 'fc-bars'}>
          {days.map(({ day, totals }) => {
            const values = series.map((item) => {
              const value = totals[item.key];
              const missing = value === null && totals[item.count] > 0;
              const display = missing ? '金额暂不可用' : amount(value);
              return { ...item, value, missing, display };
            });
            const range = { start: day, end: day };
            return (
              <div className="fc-day" key={day}>
                {values.map(({ key, label, value, missing, display }) => {
                  if (value === null && !missing) return null;
                  const positive = Number(value) >= 0;
                  return (
                    <Tooltip key={key} delay={0} closeDelay={0}>
                      <Button
                        variant="ghost"
                        className={key}
                        aria-label={day + ' · ' + label + ' · ' + display}
                        onPress={() => key === 'paidAmount'
                          ? go('payouts', paid, range)
                          : go('statements', {}, range)}
                      >
                        <i style={{
                          height: missing ? 4 : Math.max(1, Math.abs(Number(value)) / max * 74),
                          bottom: positive ? '50%' : undefined,
                          top: positive ? undefined : '50%',
                          background: missing ? 'var(--muted)' : 'var(--bar)',
                        }} />
                      </Button>
                      <Tooltip.Content placement="top" className="pointer-events-none px-3 py-2">
                        <div className="text-xs">{day}</div>
                        {values.map((item) => (
                          <div key={item.key} className="tabular-nums">
                            {item.label}（{item.date}） <strong>{item.display}</strong>
                          </div>
                        ))}
                      </Tooltip.Content>
                    </Tooltip>
                  );
                })}
                {!compact && <small>{all ? day.slice(2) : day.slice(5)}</small>}
              </div>
            );
          })}
        </div>
        {compact && (
          <div className="fc-axis" aria-hidden="true">
            {[0, 1, 2, 3, 4].map((tick) => {
              const index = Math.round((days.length - 1) * tick / 4);
              return (
                <span key={tick} style={{ left: ((index + 0.5) / days.length) * 100 + '%' }}>
                  {days[index].day.slice(2)}
                </span>
              );
            })}
          </div>
        )}
      </div>
    </div>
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
          <button className={'fc-box ' + (i === 3 && n ? 'fc-warn' : '')} key={name} onClick={() => go(t, q)}>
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
            {series.map(({ key, label, date }) => (
              <span key={key} className={'fc-legend ' + key}>{label}（{date}）</span>
            ))}
          </div>
          <DailyTrend records={data.days} all={!data.meta.start} go={go} />
        </section>
        <section className="fc-box">
          <h3>待核对</h3>
          {risks.map(([k, n, t, q]) => (
            <button className="fc-risk" disabled={!n} key={k} onClick={() => go(t, q)}>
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
          rows={data.byShop.map(({ shop, totals: t }) => [
            <button onClick={() => go('payouts', {}, { shop_pk: shop.shopPk })}>{shop.label}</button>,
            ...[t.paidAmount, t.billedAmount, t.processingAmount, t.signedDelta].map(amount),
            <button disabled={!t.mismatchCount} onClick={() => go('payouts', mismatch, { shop_pk: shop.shopPk })}>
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
      rows={items.map((b) => {
        const d = day(b.statementTime);
        return [
          <button onClick={() => open('statement', { shop_pk: b.shop.shopPk, statement_id: b.statementId })}>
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
      rows={items.map((t) => [
        <button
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
          rows={data.totals.map((c) => [c.label, amount(c.paid), amount(c.processing), amount(c.other)])}
        />
        <Grid
          sorting={sorting} titles="金额项|字段码|分类|已付款|处理中|其他|非零笔数"
          rows={data.items.map((c) => {
            function link(v: string | null, status = '', count = false) {
              return v === null ? (
                '—'
              ) : (
                <button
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
        rows={(data.items as F.Payout[]).map((p) => [
          <button onClick={() => open('payout', { shop_pk: p.shop.shopPk, payout_id: p.payoutId })}>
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
      rows={(data.items as F.Order[]).map((o) => [
        <button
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
        rows={data.items.map((h) => [
          <button onClick={() => hit(h, open)}>{h.externalId}</button>,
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
  ) => <Grid titles="收入|费用|调整|净额|公式差" rows={[[a, b, c, n, d].map(amount)]} />;
  let body;
  if ('info' in data) {
    const p = data.item,
      i = data.info;
    body = (
      <>
        <p>
          {dateTime(p.paidAt)} · {label(p.check)}
        </p>
        <Grid titles="账单合计|结算金额|差额" rows={[[p.billNet, p.settlementAmount, p.delta].map(amount)]} />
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
          <button onClick={() => open('payout', { shop_pk, payout_id: b.payoutId! })}>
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
        <button onClick={() => open('statement', { shop_pk, statement_id: t.statementId })}>
          账单 {t.statementId} ›
        </button>
        {order && (
          <button onClick={() => open('order', { shop_pk, order_id: order, currency: t.currency })}>
            订单 {order} ›
          </button>
        )}
        <Grid
          titles="分项|角色|金额"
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
      <button onClick={() => navigator.clipboard.writeText(id)}>{id} · 复制</button>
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

import { pushPageEntry } from '../../app/router';
import { ReadToast } from '../../shared/read-toast';
import { openDatePicker } from '../../shared/date-input';
import { reportingDate, shiftDay } from '../../shared/reporting-time';
import { Picker, Toggle } from './Views';
import { Button, Input, Drawer, Modal, Tooltip } from '@heroui/react';
import { useCallback, useEffect, useRef, useState } from 'react';
import type { PageProps } from '../../shared/contracts';
import type { Bootstrap, FinanceScope, Meta } from './contracts';
import { useFinance, shift, label, type Query } from './api';
import {
  Overview,
  detail,
  hit,
  listing,
  tabs,
  type Tab,
  type Entity,
  type Open,
  type Go,
  type Enter,
} from './Views';
import './finance.css';

type Screen = { tab: Tab; range: Query; filters: Query; cursors: string[]; scope: FinanceScope | null };
type Frame = { k: Entity; q: Query; cursors: string[] };
const names: Query = {
  PAYMENT: '实际打款币',
  SETTLEMENT: '结算币',
};
function shortcutRanges(today: string): [string, string, string][] {
  const yesterday = shiftDay(today, -1);
  const monthStart = today.slice(0, 8) + '01';
  const lastMonthEnd = shiftDay(monthStart, -1);
  return [
    ['昨日', yesterday, yesterday],
    ['近7天', shiftDay(today, -6), today],
    ['近30天', shiftDay(today, -29), today],
    ['本月', monthStart, today],
    ['上月', lastMonthEnd.slice(0, 8) + '01', lastMonthEnd],
    ['全部', '', ''],
  ];
}
function Pager({
  list,
  cursors,
  set,
}: {
  list: { total: number | null; nextCursor: string | null };
  cursors: string[];
  set: (c: string[]) => void;
}) {
  if (!list.total) return null;
  return (
    <div className="fc-row fc-pager">
      共 {list.total} 条 · 第 {cursors.length + 1} 页
      <Button
        size="sm"
        variant="secondary"
        isDisabled={!cursors.length}
        onPress={() => set(cursors.slice(0, -1))}
      >
        上一页
      </Button>
      <Button
        size="sm"
        variant="secondary"
        isDisabled={!list.nextCursor}
        onPress={() => set([...cursors, list.nextCursor!])}
      >
        下一页
      </Button>
    </div>
  );
}
export default function Finance({ bootstrap }: PageProps) {
  const [rev, setRev] = useState(0);
  const [denied, deny] = useState(false);
  const onDenied = useCallback(() => deny(true), []);
  const refresh = () => {
    deny(false);
    setRev((v) => v + 1);
  };
  const init = useFinance(bootstrap.rootPath, 'bootstrap', {}, rev);
  const [saved, save] = useState<Screen>();
  const b = init.data;
  return (
    <div className="fc">
      {denied ? (
        <ReadToast title="财务中心" error="登录失效或无财务权限" retry={refresh} />
      ) : !b ? (
        <ReadToast
          title="财务中心"
          loading={init.loading}
          error={init.error}
          blocked={init.blocked}
          retry={refresh}
        />
      ) : !b.shops.length || !b.currencies.length ? (
        <div className="fc-row">
          {!b.shops.length ? '暂无可用店铺' : '尚未观察到新财务数据'}
        </div>
      ) : (
        <Center
          root={bootstrap.rootPath}
          b={b}
          refresh={refresh}
          onDenied={onDenied}
          saved={saved}
          save={save}
        />
      )}
    </div>
  );
}
function Center({
  root,
  b,
  refresh,
  onDenied,
  saved,
  save,
}: {
  root: string;
  b: Bootstrap;
  refresh: () => void;
  onDenied: () => void;
  saved?: Screen;
  save: (s: Screen) => void;
}) {
  const today = reportingDate(new Date());
  const [screen, set] = useState<Screen>(
    () => saved || {
      tab: 'overview',
      range: {
        start: shiftDay(today, -6),
        end: today,
        currency: b.currencies.includes('VND') ? 'VND' : b.currencies[0],
        shop_pk: '',
      },
      filters: {},
      cursors: [],
      scope: null,
    },
  );
  const { tab, range, filters, cursors, scope } = screen;
  const [draft, edit] = useState(range),
    [word, type] = useState(filters.q || '');
  const [readRevision, setReadRevision] = useState(0);
  const [past, remember] = useState<Screen[]>([]);
  const pastRef = useRef<Screen[]>([]);
  const scrolls = useRef<number[]>([]);
  const restore = useRef<number | null>(null);
  const drawerScroll = useRef<number[]>([]);
  const lastDepth = useRef(0);
  const previous = (depth: number) => {
    const list = pastRef.current;
    if (depth >= list.length) return;
    restore.current = scrolls.current[depth] ?? 0;
    scrolls.current.length = depth;
    change(list[depth]);
    pastRef.current = list.slice(0, depth);
    remember(pastRef.current);
  };
  const previousRef = useRef(previous);
  previousRef.current = previous;
  const [stack, frames] = useState<Frame[]>([]);
  const current = stack.at(-1);
  const dialog = useRef<HTMLDivElement>(null);
  const parentQuery: Query =
    scope?.kind === 'payout' && tab !== 'overview' && tab !== 'payouts'
      ? { payout_id: scope.payoutId }
      : scope?.kind === 'statement' && ['orders', 'transactions', 'components'].includes(tab)
        ? { statement_id: scope.statementId }
        : {};
  const request = useFinance(
    root,
    tab,
    {
      ...range,
      ...filters,
      ...parentQuery,
      all_time: !range.start && !range.end ? 'true' : '',
      as_of: b.asOf,
      fx_snapshot_id: b.fxSnapshotId ?? '0',
      cursor: cursors.at(-1) || '',
    },
    readRevision,
    onDenied,
  );
  const data = request.data;
  const listBox = useRef<HTMLElement>(null);
  const sortPosition = useRef<{ field: string; left: number; top: number; tab: Tab } | null>(null);
  // biome-ignore lint/correctness/useExhaustiveDependencies: filters 变化（点击表头排序）后需要立即恢复滚动位置与排序按钮焦点，函数体内不引用它
  useEffect(() => {
    const saved = sortPosition.current;
    if (!saved || (!data && !request.error)) return;
    sortPosition.current = null;
    if (saved.tab !== tab) return;
    const button = listBox.current?.querySelector<HTMLButtonElement>(
      '[data-sort-field="' + saved.field + '"]',
    );
    const scroller = button?.closest('.fc-scroll');
    if (button && scroller) {
      scroller.scrollLeft = saved.left;
      window.scrollTo(0, saved.top);
      button.focus({ preventScroll: true });
    }
  }, [data, request.error, tab, filters]);
  const child = useFinance(
    root,
    current?.k || 'lookup',
    current
      ? {
          ...current.q,
          as_of: b.asOf,
          fx_snapshot_id: b.fxSnapshotId ?? '0',
          cursor: current.cursors.at(-1) || '',
        }
      : null,
    0,
    onDenied,
  );
  const open: Open = (k, q) => {
    const i = stack.findIndex((f) => f.k === k && Object.keys(q).every((key) => q[key] === f.q[key]));
    if (i === stack.length - 1 && i >= 0) return;
    if (i >= 0) {
      history.go(i - stack.length + 1);
      return;
    }
    drawerScroll.current[stack.length] = dialog.current?.scrollTop || 0;
    pushPageEntry({ financeDepth: stack.length + 1, financePast: past.length }, location.href);
    frames([...stack, { k, q, cursors: [] }]);
  };
  useEffect(() => {
    const pop = (e: PopStateEvent) => {
      frames((old) => old.slice(0, e.state?.financeDepth || 0));
      previousRef.current(e.state?.financePast || 0);
    };
    window.addEventListener('popstate', pop);
    return () => {
      window.removeEventListener('popstate', pop);
    };
  }, []);
  // biome-ignore lint/correctness/useExhaustiveDependencies: current 是抽屉栈顶页面，换页或换游标时都需要把抽屉滚回顶部，函数体内不引用它
  useEffect(() => {
    if (dialog.current && stack.length >= lastDepth.current) dialog.current.scrollTop = 0;
  }, [current, stack.length]);
  useEffect(() => {
    if (!child.data) return;
    if (lastDepth.current > stack.length && dialog.current)
      dialog.current.scrollTop = drawerScroll.current[stack.length] || 0;
    lastDepth.current = stack.length;
  }, [child.data, stack.length]);
  useEffect(() => {
    if (data && restore.current !== null) {
      window.scrollTo(0, restore.current);
      restore.current = null;
    }
  }, [data]);
  useEffect(() => {
    if (
      child.data &&
      'total' in child.data &&
      !('item' in child.data) &&
      child.data.total === 1 &&
      child.data.items[0]
    ) {
      hit(child.data.items[0], (k, q) => frames((old) => [...old.slice(0, -1), { k, q, cursors: [] }]));
    }
  }, [child.data]);
  const change = (s: Screen) => {
    set(s);
    edit(s.range);
    type(s.filters.q || '');
    frames([]);
    save({ ...s, cursors: [] });
  };
  const go: Go = (tab, filters, extra) => {
    scrolls.current.push(window.scrollY);
    pastRef.current = [...past, screen];
    remember(pastRef.current);
    pushPageEntry({ financePast: past.length + 1 }, location.href);
    const nextScope = screen.tab === 'overview' || tab === 'overview' || tab === 'payouts' ? null : scope;
    change({ tab, filters, range: { ...range, ...extra }, cursors: [], scope: nextScope });
  };
  const enter: Enter = (nextScope, tab, filters = {}) => {
    scrolls.current.push(window.scrollY);
    pastRef.current = [...past, screen];
    remember(pastRef.current);
    pushPageEntry({ financePast: past.length + 1 }, location.href);
    change({
      tab,
      filters,
      range: { ...range, shop_pk: nextScope.shop.shopPk, currency: nextScope.currency },
      cursors: [],
      scope: nextScope,
    });
  };
  const apply = (r: Query) => {
    pastRef.current = [];
    scrolls.current = [];
    remember([]);
    change({ ...screen, range: r, cursors: [] });
    setReadRevision((value) => value + 1);
  };
  const pickRange = (start: string, end: string) => {
    pastRef.current = [];
    scrolls.current = [];
    remember([]);
    const next: Screen = { ...screen, range: { ...range, start, end }, cursors: [] };
    set(next);
    edit((d) => ({ ...d, start, end }));
    frames([]);
    save(next);
    setReadRevision((value) => value + 1);
  };
  const filter = (update: Query) => change({ ...screen, filters: { ...filters, ...update }, cursors: [] });
  const dirty = JSON.stringify(draft) !== JSON.stringify(range);
  const choose = (key: string, title: string, values: string) => (
    <Picker
      title={title}
      value={filters[key] || ''}
      onChange={(v) => filter({ [key]: v })}
      options={[
        ['', title],
        ...values
          .split(' ')
          .map((v): [string, string] => [v, names[v] || label(v)]),
      ]}
    />
  );
  const dateTitle =
    tab === 'orders'
      ? '下单日'
      : tab === 'payouts'
        ? '付款日'
        : tab === 'overview'
          ? '付款日 / 出账日'
          : '出账日';
  const shortcuts = shortcutRanges(today);
  const reload = () => {
    if (stack.length) history.go(-stack.length);
    refresh();
  };
  const scopeTitle = scope
    ? scope.kind === 'payout'
      ? `打款 ${scope.payoutId}`
      : `${scope.payoutId ? `打款 ${scope.payoutId} › ` : ''}账单 ${scope.statementId}`
    : '全部数据';
  return (
    <>
      <div className="fc-row">
        <h2>财务中心</h2>
        <small>越南时间 · 最新出账 {b.latestBillDay || '—'}</small>
      </div>
      <nav className="fc-row" aria-label="财务报表">
        {(Object.keys(tabs) as Tab[]).map((k) => (
          <Button
            key={k}
            size="sm"
            aria-current={tab === k ? 'page' : undefined}
            variant={tab === k ? 'primary' : 'ghost'}
            onPress={() => {
              if (tab === k) return;
              if (k === 'overview' && past.at(-1)?.tab === k) {
                history.back();
                return;
              }
              pastRef.current = [];
              scrolls.current = [];
              remember([]);
              const clearScope = k === 'overview' || k === 'payouts' || (k === 'statements' && scope?.kind === 'statement');
              change({ tab: k, range, filters: {}, cursors: [], scope: clearScope ? null : scope });
            }}
          >
            {tabs[k]}
          </Button>
        ))}
      </nav>
      <form
        className="fc-box fc-row fc-filters"
        onSubmit={(e) => {
          e.preventDefault();
          apply(draft);
        }}
      >
        <Picker
          title="店铺"
          isDisabled={!!scope}
          value={draft.shop_pk}
          onChange={(v) => edit({ ...draft, shop_pk: v })}
          options={[['', '全部店铺'], ...b.shops.map((s): [string, string] => [s.shopPk, s.label])]}
        />
        {b.currencies.length > 1 && (
          <Picker
            title="原币筛选"
            isDisabled={!!scope}
            value={draft.currency}
            onChange={(v) => edit({ ...draft, currency: v })}
            options={b.currencies.map((c) => [c, '原币 ' + c])}
          />
        )}
        <span className="fc-date-title">{dateTitle}</span>
        {['start', 'end'].map((k) => (
          <input
            required={Boolean(draft.start || draft.end)}
            aria-label={k === 'start' ? '开始日期' : '结束日期'}
            key={k}
            type="date"
            min={k === 'end' ? draft.start : undefined}
            max={k === 'end' && draft.start ? shift(draft.start, 92) : undefined}
            value={draft[k]}
            onClick={openDatePicker}
            onChange={(e) => edit({ ...draft, [k]: e.target.value })}
          />
        ))}
        <Button type="submit" size="sm">
          查询
        </Button>
        {shortcuts.map(([name, start, end]) => (
          <Button
            type="button"
            size="sm"
            key={name}
            aria-pressed={draft.start === start && draft.end === end}
            variant={draft.start === start && draft.end === end ? 'secondary' : 'ghost'}
            onPress={() => {
              const current = shortcutRanges(reportingDate(new Date())).find(([key]) => key === name);
              const [, nextStart, nextEnd] = current ?? [name, start, end];
              pickRange(nextStart, nextEnd);
            }}
          >
            {name}
          </Button>
        ))}
        {dirty && <b>筛选未应用</b>}
        {scope && (
          <Button
            type="button"
            size="sm"
            variant="secondary"
            onPress={() => change({ ...screen, scope: null, cursors: [] })}
          >
            查看全部
          </Button>
        )}
      </form>
      <div className="fc-row">
        {past.length > 0 && past.at(-1)?.tab !== 'overview' && (
          <Button
            size="sm"
            variant="secondary"
            onPress={() => {
              history.back();
            }}
          >
            返回{tabs[past.at(-1)!.tab]}
          </Button>
        )}
        <FinanceInfo
          meta={data?.meta}
          asOf={b.asOf}
          dateTitle={dateTitle}
          range={range}
          ongoing={range.end === today}
          scopeLabel={`${scope?.shop.label ? `${scope.shop.label} › ` : ''}${scopeTitle}`}
          onViewUnverified={data?.meta.verifiedBills !== null && data?.meta.verifiedBills !== undefined
            && data.meta.bills !== null && data.meta.verifiedBills < data.meta.bills
            && !(tab === 'statements' && filters.check === 'UNVERIFIED')
            ? () => go('statements', { check: 'UNVERIFIED' }) : undefined}
        />
      </div>
      {tab !== 'overview' && (
        <form
          className="fc-row"
          onSubmit={(e) => {
            e.preventDefault();
            filter({ q: word.trim() });
          }}
        >
          <Input
            aria-label="列表检索"
            value={word}
            onChange={(e) => type(e.target.value)}
            placeholder={tab === 'components' ? '名称或字段码' : '精确单号'}
          />
          <Button size="sm" type="submit">
            搜索
          </Button>
          {tab !== 'components' &&
            choose(
              'status',
              '全部状态',
              tab === 'orders'
                ? 'PAID PROCESSING MIXED OTHER INCOMPLETE'
                : 'PAID PROCESSING FAILED OTHER UNKNOWN',
            )}
          {tab === 'payouts' && (
            <>
              {choose('currency_basis', '按原结算币', 'SETTLEMENT PAYMENT')}
              {choose(
                'check',
                '打款核对',
                'MATCH AMOUNT_MISMATCH MISSING_AMOUNT CURRENCY_MISMATCH NO_BILLS INCOMPARABLE',
              )}
            </>
          )}
          {tab === 'statements' && (
            <>
              {choose(
                'check',
                '明细核对',
                'MATCH UNVERIFIED BILL_ISSUE NO_DETAILS AMOUNT_MISMATCH COUNT_MISMATCH MISSING_AMOUNT',
              )}
              {choose('link', '打款关联', 'LINKED WAITING NO_REFERENCE')}
            </>
          )}
          {tab === 'transactions' && (
            <>
              {choose('type', '交易类型', 'ORDER PLATFORM_REIMBURSEMENT LOGISTICS_REIMBURSEMENT')}
              {filters.component_code}
            </>
          )}
          {tab === 'components' &&
            choose('category', '全部分类', '收入 费用佣金 物流履约 税费 结算 调整 退款 折扣')}
          {tab === 'components' && (
            <Toggle
              title="仅非零"
              value={filters.nonzero !== 'false'}
              onChange={(v) => filter({ nonzero: String(v) })}
            />
          )}
          <Button variant="ghost" size="sm" onPress={() => change({ ...screen, filters: {}, cursors: [] })}>
            清除条件
          </Button>
        </form>
      )}
      {!data ? (
        <ReadToast
          title={tabs[tab]}
          loading={request.loading}
          error={request.error}
          blocked={request.blocked}
          retry={reload}
        />
      ) : data.meta.coverage === 'NO_ROWS' && !scope ? (
        <p>尚未观察到新财务数据</p>
      ) : 'days' in data ? (
        <Overview data={data} go={go} />
      ) : (
        <section
          className="fc-box"
          ref={listBox}
          onClickCapture={(event) => {
            const button = (event.target as Element).closest<HTMLButtonElement>('[data-sort-field]');
            const scroller = button?.closest('.fc-scroll');
            if (button?.dataset.sortField && scroller) {
              sortPosition.current = {
                field: button.dataset.sortField, left: scroller.scrollLeft, top: window.scrollY, tab,
              };
            }
          }}
        >
          <h3>{scopeTitle} · {tabs[tab]}</h3>
          {listing(data, open, go, filters, filter, enter, range.currency)}
          <Pager list={data} cursors={cursors} set={(c) => set({ ...screen, cursors: c })} />
        </section>
      )}
      <Drawer.Backdrop
        isOpen={!!current}
        onOpenChange={(v) => {
          if (!v && current) history.back();
        }}
      >
        <Drawer.Content placement="right">
          <Drawer.Dialog className="fc-sheet" aria-label="单据详情">
            <Drawer.Body ref={dialog} className="fc fc-detail">
              {current && (
                <>
                  <div className="fc-row">
                    {stack.length > 1 && (
                      <Button size="sm" variant="secondary" onPress={() => history.back()}>
                        返回
                      </Button>
                    )}
                    <h3>{current.k === 'lookup' ? '跨日期查单' : label(current.k.toUpperCase()) + '详情'}</h3>
                    <Button
                      className="fc-end"
                      size="sm"
                      variant="secondary"
                      onPress={() => history.go(-stack.length)}
                    >
                      关闭
                    </Button>
                  </div>
                  {child.data ? (
                    <>
                      <FxInfo meta={child.data.meta} />
                      {detail(child.data, open, enter, range, current.q.include_adjustments === 'true', () =>
                        frames([
                          ...stack.slice(0, -1),
                          {
                            ...current,
                            q: {
                              ...current.q,
                              include_adjustments: String(current.q.include_adjustments !== 'true'),
                            },
                            cursors: [],
                          },
                        ]),
                      )}
                      {'items' in child.data && (
                        <Pager
                          list={child.data}
                          cursors={current.cursors}
                          set={(c) => frames([...stack.slice(0, -1), { ...current, cursors: c }])}
                        />
                      )}
                    </>
                  ) : (
                    <ReadToast
                      title="单据详情"
                      loading={child.loading}
                      error={child.error}
                      blocked={child.blocked}
                      retry={child.retry}
                    />
                  )}
                </>
              )}
            </Drawer.Body>
          </Drawer.Dialog>
        </Drawer.Content>
      </Drawer.Backdrop>
    </>
  );
}

function FinanceInfo({ meta, asOf, dateTitle, range, ongoing, scopeLabel, onViewUnverified }: {
  meta?: Meta;
  asOf: string;
  dateTitle: string;
  range: Query;
  ongoing: boolean;
  scopeLabel: string;
  onViewUnverified?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const content = <div className="grid gap-4 text-left text-sm leading-relaxed">
    <section>
      <h3 className="mb-1 text-sm font-semibold">汇率与币种</h3>
      <p>人民币 CNY</p>
      {meta && <FxInfo meta={meta} />}
    </section>
    <section>
      <h3 className="mb-1 text-sm font-semibold">查询范围</h3>
      <p>当前范围：{scopeLabel}</p>
      <p>{dateTitle} {range.start ? `${range.start} ~ ${range.end}` : '全部日期'}{ongoing ? ' · 进行中' : ''}</p>
    </section>
    <section>
      <h3 className="mb-1 text-sm font-semibold">数据覆盖</h3>
      {meta?.coverage && meta.coverage !== 'NO_ROWS' && <>
        <p>{meta.coverage === 'PARTIAL' ? '仅展示已采集范围' : '已观察到数据'} · 店铺 {meta.observedShops}/{meta.selectedShops}</p>
        {meta.bills !== null && <p>已核验 {meta.verifiedBills}/{meta.bills} 张</p>}
      </>}
      <p>数据截点 {new Date(asOf).toLocaleString('zh-CN', { timeZone: 'Asia/Ho_Chi_Minh' })}</p>
    </section>
  </div>;
  return <>
    <Tooltip delay={240} closeDelay={100} isDisabled={open}>
      <Button size="sm" variant="ghost" aria-haspopup="dialog" onPress={() => setOpen(true)}>数据说明</Button>
      <Tooltip.Content placement="bottom" className="w-80 max-w-[calc(100vw-32px)] px-4 py-3 whitespace-normal">
        {content}
      </Tooltip.Content>
    </Tooltip>
    {open && <Modal.Backdrop isOpen onOpenChange={setOpen}>
      <Modal.Container><Modal.Dialog>
        <Modal.CloseTrigger aria-label="关闭数据说明" />
        <Modal.Header><Modal.Heading>数据说明</Modal.Heading></Modal.Header>
        <Modal.Body className="space-y-4">
          {content}
          {onViewUnverified && <Button variant="secondary" onPress={() => { setOpen(false); onViewUnverified(); }}>查看待核验</Button>}
        </Modal.Body>
      </Modal.Dialog></Modal.Container>
    </Modal.Backdrop>}
  </>;
}

function FxInfo({ meta }: { meta: import('./contracts').Meta }) {
  return (
    <small>
      人民币折算{' '}
      {meta.fxUpdatedAt &&
        '· 汇率更新 ' +
          new Date(meta.fxUpdatedAt).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) +
          '（北京时间）'}
      {meta.fxStale && ' · 汇率已过更新期'}
      {meta.missingRates.length > 0 && (
        <b className="fc-warn"> · 缺少 {meta.missingRates.join('、')} 兑人民币汇率，相关金额显示 —</b>
      )}
    </small>
  );
}

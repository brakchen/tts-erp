import { useLoadingToast, useProgressToast } from '../../shared/read-toast';
import { useReportingDay } from '../../shared/useReportingDay';
import { displayShopName } from '../../shared/shop-name';
import { formatReportingTimestamp, REPORTING_TIME_LABEL } from '../../shared/reporting-time';
import OffsetPagination from '../../shared/OffsetPagination';
import { useOperationToast } from '../../shared/operation-toast';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Button, Disclosure, Input, Label, ListBox, Modal, Select, toast } from '@heroui/react';
import type { PageProps } from '../../shared/contracts';
import { decodeReportV2, decodeShops, optionalRecord, record, text, type ProfitRow, type RecordValue } from './contracts';
import { AD_DELIVERY_OPTIONS, ALL_SHOPS, datePresets, rollingRange, initialQuery, LISTING_STATUS_OPTIONS, parseAdDelivery, parseListingStatus, persistQuery, queryParams, readPreferences, reportingDate, type Profile, type Query } from './query';
import { useRead } from './useRead';
import FocusManager, { FocusStatus } from './FocusManager';
import { useFocusedSpus } from './useFocusedSpus';
import ReportScopeBar from './ReportScopeBar';
import Selection from './Selection';
import { FeeFacts, Summary } from './Summary';
import { ProfitabilityTable, sortLabel } from './ProfitabilityTable';
import { buildSpuIdWorkbook, downloadFile, spuIdFileName } from './exportIds';
import './profitability.css';

const emptyRows: ProfitRow[] = [];
const emptyOverview = { items: emptyRows, total: 0, totals: {}, meta: {} };
function freshnessSources(value: RecordValue | undefined): RecordValue[] { return Array.isArray(value?.sources) ? value.sources.map((raw) => optionalRecord(raw)) : []; }
function freshnessSourceLabel(source: RecordValue): string { return text(source.label ?? source.key); }
function newBatch(scope: string, firstPath: string | null) {
  return { scope, firstPath, changed: false, id: Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('') };
}

function ProfitabilityContent({ bootstrap }: PageProps) {
  const root = bootstrap.rootPath;
  const canStore = bootstrap.pageCapabilities?.spuStore === true;
  const profile: Profile = bootstrap.pageId === 'focused-spus' || !canStore ? 'focused-spus' : 'spu-roi';
  const preference = bootstrap.preferenceSubject && `tts-erp:spu-roi:v2:${root}:${bootstrap.preferenceSubject}`;
  const [query, setQuery] = useState(() => {
    const initial = initialQuery(profile, location.search, preference ? readPreferences(profile, preference) : {});
    if (!canStore && initial.shopPk === ALL_SHOPS) initial.shopPk = '';
    return initial;
  });
  const focused = query.singleShopView === 'focused';
  const [dateStart, setDateStart] = useState(query.wStart); const [dateEnd, setDateEnd] = useState(query.wEnd);
  const dateTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(dateTimer.current), []);
  const [revision, setRevision] = useState(0); const [feeDismissed, setFeeDismissed] = useState(false);
  const [shopRevision, setShopRevision] = useState(0);
  const selectionFence = useRef(0);
  const [image, setImage] = useState<string>(); const [priceCapability, setPriceCapability] = useState<boolean>();
  // 勾选只在页面层持有：表格分页/换排序会重置已加载行，但用户选中的产品 ID 跨页累积。
  const [picks, setPicks] = useState(() => new Map<string, string>());
  const pickedKeys = [...picks.keys()];
  const pickedIds = [...picks.values()]; const [exporting, setExporting] = useState(false);
  const exportNotice = useOperationToast();
  const staleToast = useRef<{ key: string; id: string } | undefined>(undefined);
  const shops = useRead(root, '/v2/commerce/channel-accounts?platform=tiktok&limit=500', decodeShops, shopRevision);
  const shop = shops.data?.find((row) => row.id === query.shopPk);
  const allShops = query.shopPk === ALL_SHOPS && Boolean(shops.data);
  const hasShopScope = Boolean(shop) || allShops;
  const day = useReportingDay();
  const today = hasShopScope ? day : null;
  useEffect(() => {
    if (!query.presetId || !today) return;
    const next = rollingRange(query.presetId, today);
    if (!next || (next.start === query.wStart && next.end === query.wEnd)) return;
    setQuery(old => ({ ...old, wStart: next.start, wEnd: next.end, offset: 0 }));
    setDateStart(next.start);
    setDateEnd(next.end);
  }, [today, query.presetId, query.wStart, query.wEnd]);
  // Reflect inversion from the inputs being edited, not the committed query, so
  // the alert is immediate even while the debounced commit below is pending.
  const dateInverted = /^\d{4}-\d{2}-\d{2}$/.test(dateStart) && /^\d{4}-\d{2}-\d{2}$/.test(dateEnd) && dateStart > dateEnd;
  const automaticDatesReady = query.datesTouched || Boolean(query.wStart && query.wEnd);
  const params = useMemo(() => queryParams(query, focused), [query, focused]);
  const basePath = hasShopScope && !dateInverted && automaticDatesReady ? `/v2/analytics/spu-roi?${params}` : null;
  // Tie both reads to one scope. A new view reuses the server's immutable report.
  const scopeKey = JSON.stringify([root, profile, focused, query.shopPk, query.wStart, query.wEnd, query.projectionLookbackDays, today, revision]);
  const [batch, setBatch] = useState(() => newBatch(scopeKey, basePath));
  if (batch.scope !== scopeKey || (basePath && !batch.firstPath)) setBatch(newBatch(scopeKey, basePath));
  else if (basePath && batch.firstPath !== basePath && !batch.changed) setBatch({ ...batch, changed: true });
  const first = !batch.changed && basePath === batch.firstPath;
  const reportPath = basePath && !focused && !query.keyword ? `${basePath}&batch=${batch.id}` : null;
  const path = reportPath ? `${reportPath}&stage=${first ? 'forecast' : 'rows'}` : basePath;
  const overview = useRead(root, path, value => decodeReportV2(value, params), revision);
  const current = useRead(root, reportPath && first && !overview.data ? `${reportPath}&stage=current` : null, value => decodeReportV2(value, params));
  const freshness = useRead(root, shop ? `/v2/sync/freshness?shop_pk=${shop.id}` : null, record, revision);
  const preview = !overview.error && current.data?.meta.forecast_pending && current.data.meta.batch === batch.id ? current.data : undefined;
  const data = overview.data ?? preview;
  const [lastComplete, setLastComplete] = useState<typeof data>();
  useEffect(() => {
    if (overview.data?.meta.batch === batch.id) setLastComplete(overview.data);
    else if (overview.error || lastComplete?.meta.batch !== batch.id) setLastComplete(undefined);
  }, [batch.id, overview.data, overview.error, lastComplete]);
  const summary = data ?? (path && overview.loading && lastComplete?.meta.batch === batch.id ? lastComplete : undefined);
  const blocked = overview.blocked || shops.blocked;
  // 提示信息统一走 toast（加载中、加载失败、服务端冷却、输入校验），页面内不再
  // 保留内联提示文案；需要重试的入口放在 toast 的 action 上。空结果等内容占位仍内联。
  useLoadingToast(exporting, '正在导出产品 ID…');
  const loadingDescription = preview && !overview.data
    ? query.sort === 'net_profit' ? '正在计算预计利润，完成后按预计利润显示商品' : '正在计算预计利润…'
    : '正在汇总商品经营数据，请稍候…';
  useProgressToast(shops.loading || overview.loading ? '正在加载经营数据' : '', loadingDescription);
  useEffect(() => {
    if (!overview.error) return;
    let id = '';
    id = toast.danger('经营数据加载失败', { description: overview.error, timeout: 0, actionProps: { children: '重试', onPress: () => { toast.close(id); setRevision((value) => value + 1); } } });
    return () => { toast.close(id); };
  }, [overview.error]);
  useEffect(() => {
    if (!shops.error) return;
    let id = '';
    id = toast.danger('店铺读取失败', { description: shops.error, timeout: 0, actionProps: { children: '重试', onPress: () => { toast.close(id); setShopRevision((value) => value + 1); } } });
    return () => { toast.close(id); };
  }, [shops.error]);
  useEffect(() => {
    if (!blocked) return;
    const id = toast.warning('服务端冷却中', { description: '冷却结束后可重试，期间筛选操作暂不生效。', timeout: 0 });
    return () => { toast.close(id); };
  }, [blocked]);
  useEffect(() => {
    if (!dateInverted) return;
    const id = toast.warning('起始日期不能晚于截止日期', { description: '输入已保留，修正日期后自动生效。', timeout: 0 });
    return () => { toast.close(id); };
  }, [dateInverted]);
  const staleSources = useMemo(() => freshnessSources(freshness.data).filter((source) => source.stale_48h === true), [freshness.data]);
  const staleKey = staleSources.map((source) => `${String(source.key)}:${text(source.synced_at)}`).join('|');
  useEffect(() => {
    if (!staleSources.length) {
      if (staleToast.current) { toast.close(staleToast.current.id); staleToast.current = undefined; }
      return;
    }
    if (staleToast.current?.key === staleKey) return;
    if (staleToast.current) toast.close(staleToast.current.id);
    const labels = staleSources.map(freshnessSourceLabel).join('、');
    const id = toast.danger('数据同步严重滞后', { description: `${labels} 已超过 48 小时未同步，页面数据可能不是最新。请立即检查同步任务。`, timeout: 0 });
    staleToast.current = { key: staleKey, id };
  }, [staleKey, staleSources]);
  useEffect(() => () => { if (staleToast.current) toast.close(staleToast.current.id); }, []);
  useEffect(() => { if (preference) persistQuery(profile, query, preference); }, [profile, query, preference]);
  useEffect(() => {
    if (query.datesTouched || !today) return;
    setQuery(old => old.shopPk !== query.shopPk || old.datesTouched ? old : { ...old, wStart: today, wEnd: today, presetId: "today" });
    setDateStart(today); setDateEnd(today);
  }, [today, query.shopPk, focused, query.datesTouched]);
  useEffect(() => { if (data && !optionalRecord(data.meta.reportScope).emptyFocus) setPriceCapability(Boolean(data.totals.priceStats || data.items.some((row) => row.priceStats))); }, [data]);
  function update(patch: Partial<Query>) {
    if (blocked) return;
    setQuery(old => ({ ...old, ...patch, offset: patch.offset ?? 0 }));
  }
  const clearFilters = { keyword: '', listingStatus: 'all', adDelivery: 'all' } as const;
  function changeScope(next: boolean) {
    if (next === focused || !canStore || blocked) return;
    update({ ...clearFilters, spuIds: [], singleShopView: next ? 'focused' : 'shop' });
    const url = new URL(location.href);
    url.searchParams.delete('spu_ids'); url.searchParams.delete('q');
    if (allShops) {
      url.searchParams.set('scope', 'all');
      if (next) url.searchParams.set('focus', 'only'); else url.searchParams.delete('focus');
    } else if (next) url.searchParams.set('scope', 'focused');
    else url.searchParams.delete('scope');
    history.replaceState(null, '', url);
  }
  function changeShop(id: string) {
    clearTimeout(dateTimer.current);
    setPriceCapability(undefined);
    update({ ...clearFilters, spuIds: [], shopPk: id,
      ...(id === ALL_SHOPS && /Price(Mean|Median)$/.test(query.sort) ? { sort: 'roi_real' } : {}) });
    const url = new URL(location.href);
    for (const key of ['q', 'spu_ids', 'scope', 'focus', 'shop_pk']) url.searchParams.delete(key);
    if (id === ALL_SHOPS) {
      url.searchParams.set('scope', 'all');
      if (focused) url.searchParams.set('focus', 'only');
    } else {
      url.searchParams.set('shop_pk', id);
      if (query.singleShopView === 'focused') url.searchParams.set('scope', 'focused');
    }
    history.replaceState(null, '', url);
  }
  function applyIds(ids: string[], keyword = "") {
    if (blocked) return;
    update({ spuIds: ids, keyword }); setRevision((value) => value + 1); const url = new URL(location.href);
    if (keyword) url.searchParams.set('q', keyword); else url.searchParams.delete('q');
    if (ids.length) url.searchParams.set('spu_ids', ids.join(',')); else url.searchParams.delete('spu_ids'); history.replaceState(null, '', url);
  }
  function commitDates(start: string, end: string, presetId?: string) {
    const url = new URL(location.href);
    if (presetId && presetId !== 'all') {
      url.searchParams.delete('w_start'); url.searchParams.delete('w_end');
    } else {
      url.searchParams.set('w_start', start); url.searchParams.set('w_end', end);
    }
    history.replaceState(null, '', url);
    update({ wStart: start, wEnd: end, datesTouched: true, presetId }); }
  // Typing a date range is one gesture; commit once after the input settles
  // instead of firing a full recompute per keystroke. Blur commits immediately.
  function scheduleDates(start: string, end: string) {
    clearTimeout(dateTimer.current);
    dateTimer.current = setTimeout(() => commitDates(start, end), 400);
  }
  function flushDates(start: string, end: string, presetId?: string) {
    clearTimeout(dateTimer.current);
    if (start !== query.wStart || end !== query.wEnd || (presetId && presetId !== query.presetId)) commitDates(start, end, presetId);
  }
  function preset(start: string, end: string, presetId: string) {
    setDateStart(start); setDateEnd(end);
    flushDates(start, end, presetId);
  }
  function selectToday() {
    // The page may have stayed open across Vietnam midnight.
    const day = reportingDate(new Date());
    preset(day, day, 'today');
  }
  const fee = optionalRecord(summary?.meta.fee); const meta = summary?.meta ?? {};
  const empty = optionalRecord(meta.reportScope).emptyFocus === true;
  useEffect(() => {
    if (!empty && priceCapability === false && /Price(Mean|Median)$/.test(query.sort)) update({sort:'roi_real'});
  }, [empty, priceCapability, query.sort]);
  const [filterKey, setFilterKey] = useState(0);
  const write = bootstrap.roleCapabilities?.readwrite === true;
  const focus = useFocusedSpus(root, allShops ? ALL_SHOPS : shop?.id ?? '', write, () => {
    setPicks(new Map()); setQuery(old => ({ ...old, offset: 0 })); setRevision(n => n + 1);
  }, selectionFence);
  const rowWriteDisabled = focus.disabled || !data || blocked || overview.loading;
  const report = optionalRecord(meta.reportScope);

  const presetOptions = datePresets(today);
  const fxTimestamp = optionalRecord(meta.fx).as_of_at;
  const reportRange = !query.wStart && !query.wEnd
    ? '全部历史'
    : query.wStart === query.wEnd ? query.wStart : `${query.wStart || '不限'} ~ ${query.wEnd || '不限'}`;
  const filterBar = <section className="erp-profit-controls" aria-label="店铺、日期与 SPU 筛选">
      <div className="erp-profit-toolbar">
      <Select className="erp-shop-picker" isDisabled={shops.loading || blocked} aria-label="当前店铺" value={`choice:${allShops ? ALL_SHOPS : shop?.id ?? ''}`} onChange={(key) => { if (typeof key === 'string') { changeShop(key.slice(7)); } } }><Label>当前店铺</Label><Select.Trigger id="shop-switcher" className="w-full"><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox><ListBox.Item id="choice:" textValue="请选择店铺" isDisabled>请选择店铺</ListBox.Item>{canStore && <ListBox.Item id={`choice:${ALL_SHOPS}`} textValue="全部店铺">全部店铺</ListBox.Item>}{shops.data?.map((row) => <ListBox.Item key={row.id} id={`choice:${row.id}`} textValue={`${displayShopName(row, row.shop_id)} · ${row.shop_id}`}>{`${displayShopName(row, row.shop_id)} · ${row.shop_id}`}</ListBox.Item>)}</ListBox></Select.Popover></Select>
      <div className="erp-profit-dates"><label>起始日<Input fullWidth className="min-w-0" id="filter-w-start" type="date" aria-label="销售/退款起始日期（空 = 不限）" value={dateStart} disabled={blocked} onChange={(event) => { const value = event.target.value; setDateStart(value); if (value) scheduleDates(value, dateEnd); }} onBlur={(event) => flushDates(event.target.value, dateEnd)} /></label><label>截止日<Input fullWidth className="min-w-0" id="filter-w-end" type="date" aria-label="销售/退款截止日期（空 = 不限）" value={dateEnd} disabled={blocked} onChange={(event) => { const value = event.target.value; setDateEnd(value); if (value) scheduleDates(dateStart, value); }} onBlur={(event) => flushDates(dateStart, event.target.value)} /></label>
      </div>
      <div className="flex flex-wrap items-center gap-2" role="group" aria-label="快捷日期范围">{presetOptions.map(({ id, label, start, end }) => <Button key={id} size="sm" variant="secondary" data-date-preset={id} aria-pressed={query.wStart === start && query.wEnd === end} isDisabled={blocked} onPress={id === 'today' ? selectToday : () => preset(start, end, id)}>{label}</Button>)}</div>
      </div>
    </section>;
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：预测样本天数选择控件随统计投影下线隐藏
  // const projectionControl = <Select className="erp-profit-projection" isDisabled={overview.loading || blocked} aria-label={focused ? '预测样本天数' : '历史风险样本天数'} value={`choice:${query.projectionLookbackDays}`} onChange={(key) => { if (typeof key === 'string') { update({ projectionLookbackDays: key.slice(7) === '90' ? 90 : 30 }); } } }><Select.Trigger id="filter-projection-lookback-days" className="w-full"><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox>{[30, 90].map((days) => <ListBox.Item key={days} id={`choice:${days}`} textValue={`${days} 天`}>{`${days} 天`}</ListBox.Item>)}</ListBox></Select.Popover></Select>;
  useEffect(() => { setPicks(new Map()); }, [query.shopPk, focused, query.wStart, query.wEnd, query.keyword, query.spuIds, query.adDelivery, query.listingStatus]);
  const pickId = useCallback((key: string, picked: boolean, spuId = key) => {
    setPicks(old => {
      const next = new Map(old);
      if (picked) next.set(key, spuId); else next.delete(key);
      return next;
    });
  }, []);
  async function exportPickedIds() {
    if (exporting || pickedIds.length === 0) return;
    setExporting(true);
    try {
      const blob = await buildSpuIdWorkbook(pickedIds);
      downloadFile(blob, spuIdFileName(allShops ? '全部店铺' : displayShopName(shop, shop?.shop_id ?? ''), today ?? reportingDate(new Date()), pickedIds.length));
      exportNotice.success(`已导出 ${pickedIds.length} 个产品 ID`);
    } catch (error: unknown) { exportNotice.failure('导出失败', error instanceof Error ? error.message : '请重试'); }
    finally { setExporting(false); }
  }
  return <div className="erp-page" data-page-profile={focused ? 'focused-spus' : 'standard-roi'}>
    {/* 2026-12-13 统计投影下线（逻辑保留待恢复）：projectionControl={projectionControl} */}
    {filterBar}
    <ReportScopeBar all={allShops} focused={focused} store={canStore} disabled={!hasShopScope || blocked} count={report.focusedCount} change={changeScope}
      manage={hasShopScope && shops.data?.length ? () => focus.setOpen(true) : undefined} />
    {hasShopScope && (focus.open ? <FocusManager root={root} allShops={allShops}
      name={shop && displayShopName(shop, shop.shop_id)} write={write} focus={focus}
      show={() => { focus.setOpen(false); changeScope(true); }} /> : <FocusStatus focus={focus} />)}
    {empty ? <section className="erp-panel erp-focus-empty"><h2>{allShops ? '全部店铺暂无重点关注的 SPU' : '本店还没有重点关注的 SPU'}</h2>
      {write && !!shops.data?.length && <Button onPress={() => focus.setOpen(true)}>添加关注</Button>}
      {canStore && <Button onPress={() => changeScope(false)}>{allShops ? '回到整体经营' : '回到全店经营'}</Button>}</section> : <>
    <Summary data={summary ?? emptyOverview} dataPending={!summary} scope={reportRange}
      modelProfit
      feeFacts={<FeeFacts fee={fee} dismissed={feeDismissed} onDismiss={() => setFeeDismissed(true)} />}
    />
      <div className="erp-profit-toolbar erp-detail-filters">
      <Select className="w-32 max-w-full" isDisabled={blocked} aria-label="上架状态" value={`choice:${query.listingStatus}`} onChange={(key) => { if (typeof key === 'string') { update({ listingStatus: parseListingStatus(key.slice(7)) }); } }}><Label>上架状态</Label><Select.Trigger id="filter-listing-status" className="w-full"><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox>{LISTING_STATUS_OPTIONS.map(({ value, label }) => <ListBox.Item key={value} id={`choice:${value}`} textValue={label}>{label}</ListBox.Item>)}</ListBox></Select.Popover></Select>
      <Select className="w-32 max-w-full" isDisabled={blocked} aria-label="投广状态" value={`choice:${query.adDelivery}`} onChange={(key) => { if (typeof key === 'string') { update({ adDelivery: parseAdDelivery(key.slice(7)) }); } }}><Label>投广状态</Label><Select.Trigger id="filter-ad-delivery" className="w-full"><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox>{AD_DELIVERY_OPTIONS.map(({ value, label }) => <ListBox.Item key={value} id={`choice:${value}`} textValue={label}>{label}</ListBox.Item>)}</ListBox></Select.Popover></Select>
      {hasShopScope && (focused || allShops ?
        <form className="erp-detail-search" key={query.shopPk + String(focused) + revision} onSubmit={event => {
          event.preventDefault(); applyIds([], String(new FormData(event.currentTarget).get('keyword') ?? '').trim());
        }}>
          <Input name="keyword" aria-label="按 SPU ID / 标题搜索" maxLength={200} defaultValue={query.keyword}
            placeholder={focused ? '搜索关注商品 ID 或标题' : '搜索 ID 或标题'} />
          <Button type="submit" isDisabled={blocked}>查询</Button>
          <Button variant="secondary" onPress={() => applyIds([])}>清空</Button>
        </form> :
        <Selection key={query.shopPk + filterKey} root={root} shopPk={shop?.id ?? ''} keyword={query.keyword}
          blocked={blocked} fence={selectionFence} applied={query.spuIds} onApply={applyIds} />)}
      </div>
    <section className="min-w-0 space-y-2" aria-label="商品经营明细"><div className="erp-detail-heading flex flex-wrap items-center justify-between gap-3"><h2 className="erp-section-heading">商品经营明细 · {focused ? '重点关注' : allShops ? '全部店铺' : '全店'}</h2><div className="flex flex-wrap items-center gap-2"><span id="sort-note" className="erp-table-meta">排序：{sortLabel(query.sort, true)} {query.order === 'asc' ? '↑' : '↓'} · {data?.total ?? '—'} / {text(report.baseCount)} 个 SPU</span>{pickedIds.length > 0 && <Button size="sm" variant="ghost" onPress={() => setPicks(new Map())}>清空已选</Button>}<Button size="sm" variant="secondary" isDisabled={pickedIds.length === 0 || exporting} aria-label={pickedIds.length > 0 ? `导出已选的 ${pickedIds.length} 个产品 ID` : '导出产品 ID（请先勾选商品）'} onPress={() => { void exportPickedIds(); }}>{pickedIds.length > 0 ? `导出产品 ID（${pickedIds.length}）` : '导出产品 ID'}</Button></div></div>

      {data && data.total === 0 && <p className="flex flex-wrap items-center gap-2">没有符合筛选条件的商品
        <Button onPress={() => { setFilterKey(n => n + 1); update({ ...clearFilters, spuIds: [] }); applyIds([]); }}>清空筛选</Button></p>}
      {hasShopScope && write && pickedKeys.length > 0 && <div className="flex flex-wrap items-center gap-2">
        <Button isDisabled={rowWriteDisabled || pickedKeys.length > 500} onPress={() => {
          if (allShops) void focus.bulk(focused ? { removeSpuPks: pickedKeys } : { addSpuPks: pickedKeys });
          else void focus.save(focused ? [] : pickedIds, focused ? pickedIds : []);
        }}>{focused ? '取消关注已选' : '关注已选'} {pickedKeys.length} 个</Button>
        {pickedKeys.length > 500 && <span>每次最多操作 500 个商品</span>}
      </div>}
      <ProfitabilityTable modelProfit toggle={hasShopScope && write ? focus.toggle : undefined} saving={rowWriteDisabled} denied={focus.denied} rows={data?.items ?? emptyRows} sort={query.sort} order={query.order} prices={!allShops && priceCapability === true} showShops={allShops} meta={meta} selected={pickedKeys} onSelect={pickId} onSort={(sort, order) => update({ sort, order })} onZoom={setImage} />
      <OffsetPagination label="SPU 管理 分页" offset={query.offset} pageSize={query.limit} total={data?.total}
        disabled={blocked || !data || (overview.loading && query.sort === 'net_profit')} onPage={(offset) => update({ offset })}
        summaryAddon={<Select className="w-40 max-w-full" isDisabled={blocked || overview.loading} aria-label="每页条数" value={`choice:${query.limit}`} onChange={(key) => { if (typeof key === 'string') { update({ limit: Number(key.slice(7)) }); } } }><Label>每页显示</Label><Select.Trigger id="filter-limit"><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox>{[50, 100, 200].map((value) => <ListBox.Item key={value} id={`choice:${value}`} textValue={String(value)}>{String(value)}</ListBox.Item>)}</ListBox></Select.Popover></Select>} />
    </section>
    </>}
    {data && !empty && <Disclosure className="erp-panel"><Disclosure.Heading><Disclosure.Trigger className="inline-flex items-center gap-2 text-left">计算依据与数据说明<Disclosure.Indicator /></Disclosure.Trigger></Disclosure.Heading><Disclosure.Content><Disclosure.Body className="space-y-3"><dl className="grid gap-3 sm:grid-cols-2">{[
      [`计算时间 · ${REPORTING_TIME_LABEL}`, formatReportingTimestamp(meta.computed_at ?? meta.calculated_at ?? meta.calculatedAt)], ['口径版本', meta.rubric_version], ['金额单位', optionalRecord(meta.currency).display ?? 'CNY'], ['经营日期', `${reportRange}（含截止日）`],
      ['源数据覆盖', `${text(optionalRecord(meta.window).coverage_first_day)} ~ ${text(optionalRecord(meta.window).coverage_last_day)}`], ['汇率快照', optionalRecord(meta.fx).snapshot_id ?? optionalRecord(meta.priceFx).snapshotId], ['汇率时间（越南时间）', formatReportingTimestamp(fxTimestamp)], ['成本基准', optionalRecord(meta.priceCost).basisFingerprint],
    ].map(([label, value]) => <div key={String(label)}><dt className="erp-table-meta">{String(label)}</dt><dd className="break-all">{text(value)}</dd></div>)}</dl>
      {Array.isArray(meta.warnings) && meta.warnings.length > 0 && <div><h3 className="font-medium">数据提示</h3><ul className="list-inside list-disc">{meta.warnings.map((warning, index) => <li key={index}>{typeof warning === 'string' ? warning : text(optionalRecord(warning).message ?? optionalRecord(warning).detail ?? optionalRecord(warning).code)}</li>)}</ul></div>}
      {/* 2026-12-13 统计投影下线（逻辑保留待恢复）：原文案含统计投影说明「预测样本窗口独立于经营日期」，随投影下线移除。 */}
      <p>当前指标均使用服务端计算值；分页和排序不改变汇总范围。</p>
    </Disclosure.Body></Disclosure.Content></Disclosure>}
    <Modal.Backdrop isOpen={Boolean(image)} onOpenChange={(open) => { if (!open) setImage(undefined); }}><Modal.Container size="lg"><Modal.Dialog><Modal.CloseTrigger aria-label="关闭图片" /><Modal.Header><Modal.Heading>商品图片</Modal.Heading></Modal.Header><Modal.Body>{image && <img src={image} alt="商品主图放大" className="max-h-[70vh] max-w-full object-contain" />}</Modal.Body></Modal.Dialog></Modal.Container></Modal.Backdrop>
    <Modal.Backdrop isOpen={Boolean(shops.data && !hasShopScope)} isDismissable={false}><Modal.Container><Modal.Dialog><Modal.Header><Modal.Heading>请选择店铺</Modal.Heading></Modal.Header><Modal.Body><p>{query.shopPk ? '原店铺不可用，请重新选择。' : '请先选择当前经营店铺。'}</p><div id="shop-modal-list" className="max-h-[50vh] space-y-2 overflow-y-auto">{canStore && <Button className="w-full justify-start" variant="secondary" onPress={() => changeShop(ALL_SHOPS)}>全部店铺</Button>}{shops.data?.length ? shops.data.map((row) => <Button className="h-auto w-full justify-start py-3 whitespace-normal" key={row.id} variant="secondary" onPress={() => changeShop(row.id)}><span className="min-w-0 break-words text-left">{displayShopName(row, row.shop_id)}<span className="block break-all text-xs">{row.shop_id}</span></span></Button>) : <p>暂无可用店铺。</p>}</div></Modal.Body></Modal.Dialog></Modal.Container></Modal.Backdrop>
  </div>;
}
export default function ProfitabilityPage(props: PageProps) { if (!props.bootstrap.pageCapabilities?.spuFocus) return <p role="alert">页面权限信息已更新，请刷新页面</p>;
  return <ProfitabilityContent key={`${props.bootstrap.preferenceSubject}:${props.bootstrap.rootPath}:${props.bootstrap.pageId}`} {...props} />; }

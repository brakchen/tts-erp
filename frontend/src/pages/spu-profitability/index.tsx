import { useReportingDay } from '../../shared/useReportingDay';
import { ForecastSources } from '../../shared/ForecastSources';
import { displayShopName } from '../../shared/shop-name';
import { formatReportingTimestamp, REPORTING_TIME_LABEL } from '../../shared/reporting-time';
import OffsetPagination from '../../shared/OffsetPagination';
import { useOperationToast } from '../../shared/operation-toast';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Button, Disclosure, Input, Label, ListBox, Modal, Select, toast } from '@heroui/react';
import type { PageProps } from '../../shared/contracts';
import { decodeFocusedOverview, decodeModelOverview, decodeShops, optionalRecord, record, text, type ProfitRow, type RecordValue } from './contracts';
import { AD_DELIVERY_OPTIONS, ALL_SHOPS, datePresets, rollingRange, initialQuery, LISTING_STATUS_OPTIONS, parseAdDelivery, parseListingStatus, persistQuery, queryParams, readPreferences, reportingDate, type Profile, type Query } from './query';
import { useRead } from './useRead';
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
  const root = bootstrap.rootPath; const profile: Profile = bootstrap.pageId === 'focused-spus' ? 'focused-spus' : 'spu-roi'; const focused = profile === 'focused-spus';
  const [query, setQuery] = useState(() => initialQuery(profile, location.search, readPreferences(profile)));
  const [dateStart, setDateStart] = useState(query.wStart); const [dateEnd, setDateEnd] = useState(query.wEnd);
  const dateTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(dateTimer.current), []);
  const [revision, setRevision] = useState(0); const [feeDismissed, setFeeDismissed] = useState(false);
  const [shopRevision, setShopRevision] = useState(0);
  const selectionFence = useRef(0);
  const [focusedCount, setFocusedCount] = useState<number | null>(null);
  const [image, setImage] = useState<string>(); const [priceCapability, setPriceCapability] = useState<boolean>();
  // 勾选只在页面层持有：表格分页/换排序会重置已加载行，但用户选中的产品 ID 跨页累积。
  const [pickedIds, setPickedIds] = useState<string[]>([]); const [exporting, setExporting] = useState(false);
  const exportNotice = useOperationToast();
  const staleToast = useRef<{ key: string; id: string } | undefined>(undefined);
  const shops = useRead(root, '/v2/commerce/channel-accounts?platform=tiktok&limit=500', decodeShops, shopRevision);
  const shop = shops.data?.find((row) => row.id === query.shopPk);
  const allShops = !focused && query.shopPk === ALL_SHOPS && Boolean(shops.data);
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
  const automaticDatesReady = focused || query.datesTouched || Boolean(query.wStart && query.wEnd);
  const params = useMemo(() => queryParams(query, focused), [query, focused]);
  const basePath = hasShopScope && !dateInverted && automaticDatesReady && (!focused || focusedCount !== null) ? `/v2/analytics/spu-roi?${params}` : null;
  // Tie both reads to one scope. A new view reuses the server's immutable report.
  const scopeKey = JSON.stringify([root, profile, query.shopPk, query.wStart, query.wEnd, query.projectionLookbackDays, today, revision]);
  const [batch, setBatch] = useState(() => newBatch(scopeKey, basePath));
  if (batch.scope !== scopeKey || (basePath && !batch.firstPath)) setBatch(newBatch(scopeKey, basePath));
  else if (basePath && batch.firstPath !== basePath && !batch.changed) setBatch({ ...batch, changed: true });
  const first = !batch.changed && basePath === batch.firstPath;
  const reportPath = basePath && !focused ? `${basePath}&batch=${batch.id}` : null;
  const path = reportPath ? `${reportPath}&stage=${first ? 'forecast' : 'rows'}` : basePath;
  const overview = useRead(root, path, focused ? decodeFocusedOverview : decodeModelOverview, revision);
  const current = useRead(root, reportPath && first && !overview.data ? `${reportPath}&stage=current` : null, decodeModelOverview);
  const freshness = useRead(root, shop ? `/v2/sync/freshness?shop_pk=${shop.id}` : null, record);
  const preview = current.data?.meta.forecast_pending && current.data.meta.batch === batch.id ? current.data : undefined;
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
  useEffect(() => {
    if (!shops.loading && !overview.loading) return;
    const id = toast('正在加载经营数据', { description: '正在按当前筛选条件计算 SPU ROI，请稍候…', isLoading: true, timeout: 0 });
    return () => { toast.close(id); };
  }, [shops.loading, overview.loading]);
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
  useEffect(() => { persistQuery(profile, query); }, [profile, query]);
  useEffect(() => {
    if (focused || query.datesTouched || !today) return;
    setQuery(old => old.shopPk !== query.shopPk || old.datesTouched ? old : { ...old, wStart: today, wEnd: today });
    setDateStart(today); setDateEnd(today);
  }, [today, query.shopPk, focused, query.datesTouched]);
  useEffect(() => { if (data) setPriceCapability(Boolean(data.totals.priceStats || data.items.some((row) => row.priceStats))); }, [data]);
  const focusedChanged = useCallback((count: number | null) => { setFocusedCount(count); if (count !== null) setQuery((old) => old.offset === 0 ? old : { ...old, offset: 0 }); setRevision((value) => value + 1); }, []);
  function update(patch: Partial<Query>) {
    if (blocked) return;
    setQuery((old) => ({ ...old, ...patch, offset: patch.offset ?? 0 }));
  }
  function changeShop(id: string) {
    clearTimeout(dateTimer.current);
    if (!query.datesTouched) { setDateStart(''); setDateEnd(''); }
    setFocusedCount(null); setPriceCapability(undefined); update({ shopPk: id, spuIds: [], ...(id === ALL_SHOPS && /^(purchase|originalSale|paid)Price/.test(query.sort) ? { sort: 'roi_real' } : {}), ...(!query.datesTouched ? { wStart: '', wEnd: '' } : {}) });
    const url = new URL(location.href); if (id === ALL_SHOPS) { url.searchParams.delete('shop_pk'); url.searchParams.set('scope', 'all'); } else { url.searchParams.set('shop_pk', id); url.searchParams.delete('scope'); } url.searchParams.delete('spu_ids'); history.replaceState(null, '', url);
  }
  function applyIds(ids: string[]) {
    if (blocked) return;
    if (ids.length === query.spuIds.length && ids.every((id, i) => query.spuIds[i] === id)) {
      setRevision(value => value + 1);
    }
    update({ spuIds: ids }); const url = new URL(location.href); if (ids.length) url.searchParams.set('spu_ids', ids.join(',')); else url.searchParams.delete('spu_ids'); history.replaceState(null, '', url);
  }
  function commitDates(start: string, end: string, presetId?: string) { update({ wStart: start, wEnd: end, datesTouched: true, presetId }); }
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
  const presetOptions = datePresets(today);
  const fxTimestamp = optionalRecord(meta.fx).as_of_at;
  const reportRange = !query.wStart && !query.wEnd
    ? '全部历史'
    : `${query.wStart || '不限'} ~ ${query.wEnd || '不限'}`;
  const filterBar = <section className="erp-profit-controls" aria-label="店铺、日期与 SPU 筛选">
      <p className="erp-table-meta"><span>{REPORTING_TIME_LABEL}</span> · 起止日期均为空时，统计全部历史（含今天）</p>
      <div className="erp-profit-toolbar">
      <Select className="erp-shop-picker" isDisabled={shops.loading || blocked} aria-label="当前店铺" value={`choice:${allShops ? ALL_SHOPS : shop?.id ?? ''}`} onChange={(key) => { if (typeof key === 'string') { changeShop(key.slice(7)); } } }><Label>当前店铺</Label><Select.Trigger id="shop-switcher" className="w-full"><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox><ListBox.Item id="choice:" textValue="请选择店铺" isDisabled>请选择店铺</ListBox.Item>{!focused && <ListBox.Item id={`choice:${ALL_SHOPS}`} textValue="全部店铺">全部店铺</ListBox.Item>}{shops.data?.map((row) => <ListBox.Item key={row.id} id={`choice:${row.id}`} textValue={`${displayShopName(row, row.shop_id)} · ${row.shop_id}`}>{`${displayShopName(row, row.shop_id)} · ${row.shop_id}`}</ListBox.Item>)}</ListBox></Select.Popover></Select>
      <div className="erp-profit-dates"><label>起始日<Input fullWidth className="min-w-0" id="filter-w-start" type="date" aria-label="销售/退款起始日期（空 = 不限）" value={dateStart} disabled={blocked} onChange={(event) => { const value = event.target.value; setDateStart(value); if (value) scheduleDates(value, dateEnd); }} onBlur={(event) => flushDates(event.target.value, dateEnd)} /></label><label>截止日<Input fullWidth className="min-w-0" id="filter-w-end" type="date" aria-label="销售/退款截止日期（空 = 不限）" value={dateEnd} disabled={blocked} onChange={(event) => { const value = event.target.value; setDateEnd(value); if (value) scheduleDates(dateStart, value); }} onBlur={(event) => flushDates(dateStart, event.target.value)} /></label>
      </div>
      <div className="flex flex-wrap items-center gap-2" role="group" aria-label="快捷日期范围">{presetOptions.map(({ id, label, start, end }) => <Button key={id} size="sm" variant="secondary" data-date-preset={id} aria-pressed={query.wStart === start && query.wEnd === end} isDisabled={blocked} onPress={id === 'today' ? selectToday : () => preset(start, end, id)}>{label}</Button>)}</div>
      <Select className="w-32 max-w-full" isDisabled={blocked} aria-label="上架状态" value={`choice:${query.listingStatus}`} onChange={(key) => { if (typeof key === 'string') { update({ listingStatus: parseListingStatus(key.slice(7)) }); } }}><Label>上架状态</Label><Select.Trigger id="filter-listing-status" className="w-full"><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox>{LISTING_STATUS_OPTIONS.map(({ value, label }) => <ListBox.Item key={value} id={`choice:${value}`} textValue={label}>{label}</ListBox.Item>)}</ListBox></Select.Popover></Select>
      <Select className="w-32 max-w-full" isDisabled={blocked} aria-label="投广状态" value={`choice:${query.adDelivery}`} onChange={(key) => { if (typeof key === 'string') { update({ adDelivery: parseAdDelivery(key.slice(7)) }); } }}><Label>投广状态</Label><Select.Trigger id="filter-ad-delivery" className="w-full"><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox>{AD_DELIVERY_OPTIONS.map(({ value, label }) => <ListBox.Item key={value} id={`choice:${value}`} textValue={label}>{label}</ListBox.Item>)}</ListBox></Select.Popover></Select>
      </div>

      {hasShopScope && <Selection key={`${root}:${query.shopPk}:${profile}`} root={root} shopPk={shop?.id ?? ''} allShops={allShops} focused={focused} canWrite={bootstrap.roleCapabilities?.readwrite === true} blocked={blocked} fence={selectionFence} applied={query.spuIds} onApply={applyIds} onFocused={focusedChanged} />}
    </section>;
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：预测样本天数选择控件随统计投影下线隐藏
  // const projectionControl = <Select className="erp-profit-projection" isDisabled={overview.loading || blocked} aria-label={focused ? '预测样本天数' : '历史风险样本天数'} value={`choice:${query.projectionLookbackDays}`} onChange={(key) => { if (typeof key === 'string') { update({ projectionLookbackDays: key.slice(7) === '90' ? 90 : 30 }); } } }><Select.Trigger id="filter-projection-lookback-days" className="w-full"><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox>{[30, 90].map((days) => <ListBox.Item key={days} id={`choice:${days}`} textValue={`${days} 天`}>{`${days} 天`}</ListBox.Item>)}</ListBox></Select.Popover></Select>;
  useEffect(() => { setPickedIds([]); }, [query.shopPk]);
  const pickId = useCallback((spuId: string, picked: boolean) => {
    setPickedIds((old) => picked ? (old.includes(spuId) ? old : [...old, spuId]) : old.filter((id) => id !== spuId));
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
    {preview && !overview.data && !overview.error && <p role="status" className="text-sm text-muted">正在计算预计利润{query.sort === 'net_profit' ? '，完成后按预计利润显示商品' : '…'}</p>}
    {summary && !summary.meta.forecast_pending && <ForecastSources value={summary.meta.sources} quality={summary.totals.forecast_quality} />}
    <Summary data={summary ?? emptyOverview} dataPending={!summary} scope={reportRange}
      modelProfit={!focused}
      feeFacts={<FeeFacts fee={fee} dismissed={feeDismissed} onDismiss={() => setFeeDismissed(true)} />}
    />
    {filterBar}
    <section className="min-w-0 space-y-4" aria-label="商品经营明细"><div className="flex flex-wrap items-center justify-between gap-3"><h2 className="erp-section-heading">商品经营明细</h2><div className="flex flex-wrap items-center gap-2"><span id="sort-note" className="erp-table-meta">排序：{sortLabel(query.sort, !focused)} {query.order === 'asc' ? '↑' : '↓'} · {data?.total ?? '—'} 条</span>{pickedIds.length > 0 && <Button size="sm" variant="ghost" onPress={() => setPickedIds([])}>清空已选</Button>}<Button size="sm" variant="secondary" isDisabled={pickedIds.length === 0 || exporting} aria-label={pickedIds.length > 0 ? `导出已选的 ${pickedIds.length} 个产品 ID` : '导出产品 ID（请先勾选商品）'} onPress={() => { void exportPickedIds(); }}>{exporting ? '导出中…' : pickedIds.length > 0 ? `导出产品 ID（${pickedIds.length}）` : '导出产品 ID'}</Button></div></div>
      {focused && focusedCount === 0 && <p>尚未关注 SPU，请在上方搜索并添加。当前范围仍为关注清单。</p>}
      <ProfitabilityTable root={root} modelProfit={!focused} rows={data?.items ?? emptyRows} sort={query.sort} order={query.order} prices={!focused && priceCapability === true} showShops={allShops} meta={meta} selected={pickedIds} onSelect={pickId} onSort={(sort, order) => update({ sort, order })} onZoom={setImage} />
      <OffsetPagination label="SPU ROI 分页" offset={query.offset} pageSize={query.limit} total={data?.total}
        disabled={blocked || !data || (overview.loading && query.sort === 'net_profit')} onPage={(offset) => update({ offset })}
        summaryAddon={<Select className="w-40 max-w-full" isDisabled={blocked || overview.loading} aria-label="每页条数" value={`choice:${query.limit}`} onChange={(key) => { if (typeof key === 'string') { update({ limit: Number(key.slice(7)) }); } } }><Label>每页显示</Label><Select.Trigger id="filter-limit"><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox>{[50, 100, 200].map((value) => <ListBox.Item key={value} id={`choice:${value}`} textValue={String(value)}>{String(value)}</ListBox.Item>)}</ListBox></Select.Popover></Select>} />
    </section>
    {data && <Disclosure className="erp-panel"><Disclosure.Heading><Disclosure.Trigger className="inline-flex items-center gap-2 text-left">计算依据与数据说明<Disclosure.Indicator /></Disclosure.Trigger></Disclosure.Heading><Disclosure.Content><Disclosure.Body className="space-y-3"><dl className="grid gap-3 sm:grid-cols-2">{[
      ['计算时间（越南时间）', formatReportingTimestamp(meta.computed_at ?? meta.calculated_at ?? meta.calculatedAt)], ['口径版本', meta.rubric_version], ['金额单位', optionalRecord(meta.currency).display ?? 'CNY'], ['经营日期', `${reportRange}（含截止日）`],
      ['源数据覆盖', `${text(optionalRecord(meta.window).coverage_first_day)} ~ ${text(optionalRecord(meta.window).coverage_last_day)}`], ['汇率快照', optionalRecord(meta.fx).snapshot_id ?? optionalRecord(meta.priceFx).snapshotId], ['汇率时间（越南时间）', formatReportingTimestamp(fxTimestamp)], ['成本基准', optionalRecord(meta.priceCost).basisFingerprint],
    ].map(([label, value]) => <div key={String(label)}><dt className="erp-table-meta">{String(label)}</dt><dd className="break-all">{text(value)}</dd></div>)}</dl>
      {Array.isArray(meta.warnings) && meta.warnings.length > 0 && <div><h3 className="font-medium">数据提示</h3><ul className="list-inside list-disc">{meta.warnings.map((warning, index) => <li key={index}>{typeof warning === 'string' ? warning : text(optionalRecord(warning).message ?? optionalRecord(warning).detail ?? optionalRecord(warning).code)}</li>)}</ul></div>}
      {/* 2026-12-13 统计投影下线（逻辑保留待恢复）：原文案含统计投影说明「预测样本窗口独立于经营日期」，随投影下线移除。 */}
      <p>当前指标均使用服务端计算值；分页和排序不改变汇总范围。</p>
    </Disclosure.Body></Disclosure.Content></Disclosure>}
    <Modal.Backdrop isOpen={Boolean(image)} onOpenChange={(open) => { if (!open) setImage(undefined); }}><Modal.Container size="lg"><Modal.Dialog><Modal.CloseTrigger aria-label="关闭图片" /><Modal.Header><Modal.Heading>商品图片</Modal.Heading></Modal.Header><Modal.Body>{image && <img src={image} alt="商品主图放大" className="max-h-[70vh] max-w-full object-contain" />}</Modal.Body></Modal.Dialog></Modal.Container></Modal.Backdrop>
    <Modal.Backdrop isOpen={Boolean(shops.data && !hasShopScope)} isDismissable={false}><Modal.Container><Modal.Dialog><Modal.Header><Modal.Heading>请选择店铺</Modal.Heading></Modal.Header><Modal.Body><p>{query.shopPk ? '原店铺不可用，请重新选择。' : '请先选择当前经营店铺。'}</p><div id="shop-modal-list" className="max-h-[50vh] space-y-2 overflow-y-auto">{!focused && <Button className="w-full justify-start" variant="secondary" onPress={() => changeShop(ALL_SHOPS)}>全部店铺</Button>}{shops.data?.length ? shops.data.map((row) => <Button className="h-auto w-full justify-start py-3 whitespace-normal" key={row.id} variant="secondary" onPress={() => changeShop(row.id)}><span className="min-w-0 break-words text-left">{displayShopName(row, row.shop_id)}<span className="block break-all text-xs">{row.shop_id}</span></span></Button>) : <p>暂无可用店铺。</p>}</div></Modal.Body></Modal.Dialog></Modal.Container></Modal.Backdrop>
  </div>;
}
export default function ProfitabilityPage(props: PageProps) { return <ProfitabilityContent key={`${props.bootstrap.rootPath}:${props.bootstrap.pageId}`} {...props} />; }

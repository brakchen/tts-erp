import { displayShopName } from '../../shared/shop-name';
import OffsetPagination from '../../shared/OffsetPagination';
import { useOperationToast } from '../../shared/operation-toast';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Button, Checkbox, Disclosure, Input, Label, ListBox, Modal, Select, toast } from '@heroui/react';
import type { PageProps } from '../../shared/contracts';
import { decodeOverview, decodeShops, optionalRecord, record, text, type ProfitRow, type RecordValue } from './contracts';
import { datePresets, initialQuery, persistQuery, queryParams, readPreferences, reportingDate, reportingZone, shiftDay, type Profile, type Query } from './query';
import { useRead } from './useRead';
import Selection from './Selection';
import { FeeFacts, PriceSummary, Summary } from './Summary';
import { ProfitabilityTable, sortLabel } from './ProfitabilityTable';
import DrillDetails from './DrillDetails';
import { buildSpuIdWorkbook, downloadFile, spuIdFileName } from './exportIds';
import './profitability.css';

const emptyRows: ProfitRow[] = [];
const emptyOverview = { items: emptyRows, total: 0, totals: {}, meta: {} };
function displayTimestamp(value: unknown, region?: string | null): string { if (typeof value !== 'string') return '—'; const date = new Date(value); const zone = reportingZone(region); return Number.isNaN(date.getTime()) || !zone ? value : new Intl.DateTimeFormat('zh-CN', { timeZone: zone, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).format(date); }
function freshnessSources(value: RecordValue | undefined): RecordValue[] { return Array.isArray(value?.sources) ? value.sources.map((raw) => optionalRecord(raw)) : []; }
function freshnessSourceLabel(source: RecordValue): string { return text(source.label ?? source.key); }
function ProfitabilityContent({ bootstrap }: PageProps) {
  const root = bootstrap.rootPath; const profile: Profile = bootstrap.pageId === 'focused-spus' ? 'focused-spus' : 'spu-roi'; const focused = profile === 'focused-spus';
  const [query, setQuery] = useState(() => initialQuery(profile, location.search, readPreferences(profile)));
  const [dateStart, setDateStart] = useState(query.wStart); const [dateEnd, setDateEnd] = useState(query.wEnd);
  const dateTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(dateTimer.current), []);
  const [revision, setRevision] = useState(0); const [more, setMore] = useState(false); const [feeDismissed, setFeeDismissed] = useState(false);
  const [shopRevision, setShopRevision] = useState(0); const detailFence = useRef(0);
  const selectionFence = useRef(0);
  const [focusedCount, setFocusedCount] = useState<number | null>(null); const [drill, setDrill] = useState<{ row: ProfitRow; host: HTMLElement }>();
  const [image, setImage] = useState<string>(); const [priceCapability, setPriceCapability] = useState<boolean>();
  // 勾选只在页面层持有：表格分页/换排序会重置已加载行，但用户选中的产品 ID 跨页累积。
  const [pickedIds, setPickedIds] = useState<string[]>([]); const [exporting, setExporting] = useState(false);
  const exportNotice = useOperationToast();
  const [freshnessHost, setFreshnessHost] = useState<HTMLElement | null>(null);
  const staleToast = useRef<{ key: string; id: string } | undefined>(undefined);
  useEffect(() => { setFreshnessHost(document.getElementById('erp-header-extra')); }, []);
  const cache = useRef(new Map<string, RecordValue>());
  const shops = useRead(root, '/v2/commerce/channel-accounts?platform=tiktok&limit=500', decodeShops, shopRevision);
  const shop = shops.data?.find((row) => row.id === query.shopPk);
  const today = shop ? reportingDate(new Date(), shop.region) : null;
  const unknownZone = !focused && Boolean(shop) && !today;
  // Reflect inversion from the inputs being edited, not the committed query, so
  // the alert is immediate even while the debounced commit below is pending.
  const dateInverted = /^\d{4}-\d{2}-\d{2}$/.test(dateStart) && /^\d{4}-\d{2}-\d{2}$/.test(dateEnd) && dateStart > dateEnd;
  const automaticDatesReady = focused || query.datesTouched || Boolean(query.wStart && query.wEnd);
  const params = useMemo(() => queryParams(query, focused), [query, focused]);
  const path = shop && !unknownZone && !dateInverted && automaticDatesReady && (!focused || focusedCount !== null) ? `/v2/analytics/spu-roi?${params}` : null;
  const overview = useRead(root, path, decodeOverview, revision);
  const freshness = useRead(root, shop ? `/v2/sync/freshness?shop_pk=${shop.id}` : null, record, revision);
  const enums = useRead(root, '/v2/config/enum-map', record);
  const data = overview.data; const blocked = overview.blocked || shops.blocked;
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
    id = toast.danger('经营概览加载失败', { description: overview.error, timeout: 0, actionProps: { children: '重试', onPress: () => { toast.close(id); setRevision((value) => value + 1); } } });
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
  useEffect(() => {
    if (!unknownZone) return;
    const id = toast.warning('当前店铺地区无法确定报表时区', { description: '请先补充受支持的地区。', timeout: 0 });
    return () => { toast.close(id); };
  }, [unknownZone]);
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
    if (focused || query.datesTouched || !today || !shop) return;
    const yesterday = shiftDay(today, -1); setQuery((old) => old.shopPk !== shop.id || old.datesTouched ? old : { ...old, wStart: yesterday, wEnd: yesterday });
    setDateStart(yesterday); setDateEnd(yesterday);
  }, [today, shop?.id, focused, query.datesTouched]);
  useEffect(() => { if (data) setPriceCapability(Boolean(data.totals.priceStats || data.items.some((row) => row.priceStats))); }, [data]);
  useEffect(() => { cache.current.clear(); setDrill(undefined); }, [root, path, revision]);
  const focusedChanged = useCallback((count: number | null) => { setFocusedCount(count); if (count !== null) setQuery((old) => old.offset === 0 ? old : { ...old, offset: 0 }); setRevision((value) => value + 1); }, []);
  function update(patch: Partial<Query>) {
    if (blocked) return;
    setDrill(undefined); cache.current.clear();
    setQuery((old) => ({ ...old, ...patch, offset: patch.offset ?? 0 }));
  }
  function changeShop(id: string) {
    clearTimeout(dateTimer.current);
    setFocusedCount(null); setPriceCapability(undefined); update({ shopPk: id, spuIds: [], ...(!query.datesTouched ? { wStart: '', wEnd: '' } : {}) });
    const url = new URL(location.href); url.searchParams.set('shop_pk', id); url.searchParams.delete('spu_ids'); history.replaceState(null, '', url);
  }
  function applyIds(ids: string[]) {
    if (blocked) return;
    update({ spuIds: ids }); const url = new URL(location.href); if (ids.length) url.searchParams.set('spu_ids', ids.join(',')); else url.searchParams.delete('spu_ids'); history.replaceState(null, '', url);
  }
  function commitDates(start: string, end: string) { update({ wStart: start, wEnd: end, datesTouched: true }); }
  // Typing a date range is one gesture; commit once after the input settles
  // instead of firing a full recompute per keystroke. Blur commits immediately.
  function scheduleDates(start: string, end: string) {
    clearTimeout(dateTimer.current);
    dateTimer.current = setTimeout(() => commitDates(start, end), 400);
  }
  function flushDates(start: string, end: string) {
    clearTimeout(dateTimer.current);
    if (start !== query.wStart || end !== query.wEnd) commitDates(start, end);
  }
  function preset(start: string, end: string) {
    setDateStart(start); setDateEnd(end); flushDates(start, end);
  }
  const closeDrill = useCallback(() => { setDrill(undefined); }, []);
  const receiveDrill = useCallback((row: ProfitRow | null, host: HTMLElement | null) => { setDrill(row && host ? { row, host } : undefined); }, []);
  const fee = optionalRecord(data?.meta.fee); const meta = data?.meta ?? {};
  const presetOptions = datePresets(today);
  const filterBar = <section className="erp-panel erp-profit-controls" aria-label="店铺、日期与 SPU 筛选">
      <div className="erp-profit-toolbar">
      <Select className="erp-shop-picker" isDisabled={shops.loading || blocked} aria-label="当前店铺" value={`choice:${shop?.id ?? ''}`} onChange={(key) => { if (typeof key === 'string') { changeShop(key.slice(7)); } } }><Label>当前店铺</Label><Select.Trigger id="shop-switcher" className="w-full"><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox><ListBox.Item id="choice:" textValue="请选择店铺" isDisabled>请选择店铺</ListBox.Item>{shops.data?.map((row) => <ListBox.Item key={row.id} id={`choice:${row.id}`} textValue={`${displayShopName(row, row.shop_id)} · ${row.shop_id}`}>{`${displayShopName(row, row.shop_id)} · ${row.shop_id}`}</ListBox.Item>)}</ListBox></Select.Popover></Select>
      <div className="erp-profit-dates"><label>起始日<Input fullWidth className="min-w-0" id="filter-w-start" type="date" aria-label="销售/退款起始日期（空 = 不限）" value={dateStart} disabled={blocked} onChange={(event) => { const value = event.target.value; setDateStart(value); if (value) scheduleDates(value, dateEnd); }} onBlur={(event) => flushDates(event.target.value, dateEnd)} /></label><label>截止日<Input fullWidth className="min-w-0" id="filter-w-end" type="date" aria-label="销售/退款截止日期（空 = 不限）" value={dateEnd} disabled={blocked} onChange={(event) => { const value = event.target.value; setDateEnd(value); if (value) scheduleDates(dateStart, value); }} onBlur={(event) => flushDates(dateStart, event.target.value)} /></label>
      </div>
      <div className="flex flex-wrap items-center gap-2" role="group" aria-label="快捷日期范围">{presetOptions.map(({ id, label, start, end }) => <Button key={id} size="sm" variant="secondary" data-date-preset={id} aria-pressed={query.wStart === start && query.wEnd === end} isDisabled={blocked} onPress={() => preset(start, end)}>{label}</Button>)}</div>
      <Checkbox id="filter-listed-only" isSelected={query.listedOnly} isDisabled={blocked} onChange={(checked) => update({ listedOnly: checked, delistedOnly: false })}><Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control>仅展示已上架</Checkbox.Content></Checkbox>
      <Checkbox id="filter-delisted-only" isSelected={query.delistedOnly} isDisabled={blocked} onChange={(checked) => update({ delistedOnly: checked, listedOnly: false })}><Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control>只看下架</Checkbox.Content></Checkbox>
      <Button id="btn-toolbar-more" size="sm" variant="ghost" isDisabled={blocked} aria-expanded={more} aria-controls="toolbar-more" onPress={() => setMore(!more)}>更多{!more && (query.feePercent || query.includeAll !== focused) ? ' · 已设置' : ''}</Button>
      </div>

      {more && <div id="toolbar-more" className="flex flex-wrap items-center gap-4"><label>临时佣金费率（%）<Input id="filter-fee" aria-label="临时覆写平台佣金费率（百分比）" inputMode="decimal" value={query.feePercent} disabled={blocked} placeholder="留空使用实测 / 基线" onChange={(event) => update({ feePercent: event.target.value })} /></label><Checkbox id="filter-include-all" isSelected={query.includeAll} isDisabled={blocked} onChange={(checked) => update({ includeAll: checked })}><Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control>含无活动 SPU</Checkbox.Content></Checkbox></div>}
      {shop && <Selection key={`${root}:${shop.id}:${profile}`} root={root} shopPk={shop.id} focused={focused} canWrite={bootstrap.roleCapabilities?.readwrite === true} blocked={blocked} fence={selectionFence} applied={query.spuIds} onApply={applyIds} onFocused={focusedChanged} />}
    </section>;
  const projectionControl = <Select className="erp-profit-projection" isDisabled={overview.loading || blocked} aria-label="预测样本天数" value={`choice:${query.projectionLookbackDays}`} onChange={(key) => { if (typeof key === 'string') { update({ projectionLookbackDays: key.slice(7) === '90' ? 90 : 30 }); } } }><Select.Trigger id="filter-projection-lookback-days" className="w-full"><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox>{[30, 90].map((days) => <ListBox.Item key={days} id={`choice:${days}`} textValue={`${days} 天`}>{`${days} 天`}</ListBox.Item>)}</ListBox></Select.Popover></Select>;
  const freshnessSection = <section id="data-freshness" className="erp-profit-freshness" aria-label="数据更新" aria-live="polite">
    <span className="erp-profit-freshness-title">数据更新</span>
    <div className="erp-profit-freshness-content">
      <div className="erp-profit-freshness-sources">{freshness.error ? <span>同步时间加载失败</span> : Array.isArray(freshness.data?.sources) ? freshness.data.sources.map((raw) => {
        const source = optionalRecord(raw);
        const severity = ['ok', 'crit', 'unknown'].includes(String(source.severity)) ? String(source.severity) : 'unknown';
        return <span className="erp-freshness-source" key={String(source.key)} data-source={String(source.key)} data-severity={severity} title={text(source.synced_at)}>
          <span className="erp-freshness-label"><i className="erp-freshness-dot" aria-hidden="true" /><strong>{text(source.label ?? source.key)}</strong>{severity === 'crit' ? ' · 滞后' : ''}</span>
          <time dateTime={typeof source.synced_at === 'string' ? source.synced_at : undefined}>{displayTimestamp(source.synced_at, shop?.region)}</time>
        </span>;
      }) : <span>—</span>}</div>
      <div className="erp-profit-freshness-fx"><span className="erp-freshness-source" data-source="fx" data-severity="unknown"><span className="erp-freshness-label"><i className="erp-freshness-dot" aria-hidden="true" /><strong>汇率快照</strong></span><time title={text(optionalRecord(meta.fx).as_of_at)}>{displayTimestamp(optionalRecord(meta.fx).as_of_at, shop?.region)}</time></span></div>
    </div>
  </section>;
  useEffect(() => { setPickedIds([]); }, [query.shopPk]);
  const pickId = useCallback((spuId: string, picked: boolean) => {
    setPickedIds((old) => picked ? (old.includes(spuId) ? old : [...old, spuId]) : old.filter((id) => id !== spuId));
  }, []);
  async function exportPickedIds() {
    if (exporting || pickedIds.length === 0) return;
    setExporting(true);
    try {
      const blob = await buildSpuIdWorkbook(pickedIds);
      downloadFile(blob, spuIdFileName(displayShopName(shop, shop?.shop_id ?? ''), today ?? new Date().toISOString().slice(0, 10), pickedIds.length));
      exportNotice.success(`已导出 ${pickedIds.length} 个产品 ID`);
    } catch (error: unknown) { exportNotice.failure('导出失败', error instanceof Error ? error.message : '请重试'); }
    finally { setExporting(false); }
  }
  return <div className="erp-page" data-page-profile={focused ? 'focused-spus' : 'standard-roi'}>
    <Summary data={data ?? emptyOverview} dataPending={!data} scope={`${query.wStart || '不限'} ~ ${query.wEnd || '不限'}`}
      reportingRegion={shop?.region} projectionControl={projectionControl}
      salesPrices={!focused && <PriceSummary data={data} supported={priceCapability} loading={overview.loading} error={overview.error} kind="sales" />}
      costPrices={!focused && <PriceSummary data={data} supported={priceCapability} loading={overview.loading} error={overview.error} kind="purchase" />}
      feeFacts={focused ? <FeeFacts fee={fee} dismissed={feeDismissed} onDismiss={() => setFeeDismissed(true)} /> : undefined}
    />
    {freshnessHost ? createPortal(freshnessSection, freshnessHost) : freshnessSection}
    {filterBar}
    <section className="erp-panel min-w-0 space-y-4" aria-label="商品经营明细"><div className="flex flex-wrap items-center justify-between gap-3"><div><h2 className="erp-section-heading">商品经营明细</h2></div><div className="flex flex-wrap items-center gap-2"><span id="sort-note" className="erp-table-meta">排序：{sortLabel(query.sort)} {query.order === 'asc' ? '↑' : '↓'} · {data?.total ?? '—'} 条</span>{pickedIds.length > 0 && <Button size="sm" variant="ghost" onPress={() => setPickedIds([])}>清空已选</Button>}<Button size="sm" variant="secondary" isDisabled={pickedIds.length === 0 || exporting} aria-label={pickedIds.length > 0 ? `导出已选的 ${pickedIds.length} 个产品 ID` : '导出产品 ID（请先勾选商品）'} onPress={() => { void exportPickedIds(); }}>{exporting ? '导出中…' : pickedIds.length > 0 ? `导出产品 ID（${pickedIds.length}）` : '导出产品 ID'}</Button></div></div>
      {focused && focusedCount === 0 && <p>尚未关注 SPU，请在上方搜索并添加。当前范围仍为关注清单。</p>}
      <ProfitabilityTable root={root} rows={data?.items ?? emptyRows} sort={query.sort} order={query.order} prices={!focused && priceCapability === true} meta={meta} selectedKey={drill?.row.spu_pk ?? null} selected={pickedIds} onSelect={pickId} onSort={(sort, order) => update({ sort, order })} onDrill={receiveDrill} onZoom={setImage} />
      <OffsetPagination label="SPU ROI 分页" offset={query.offset} pageSize={query.limit} total={data?.total}
        disabled={blocked || overview.loading || !data} onPage={(offset) => update({ offset })}
        summaryAddon={<Select className="w-40 max-w-full" isDisabled={blocked || overview.loading} aria-label="每页条数" value={`choice:${query.limit}`} onChange={(key) => { if (typeof key === 'string') { update({ limit: Number(key.slice(7)) }); } } }><Label>每页显示</Label><Select.Trigger id="filter-limit"><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox>{[50, 100, 200].map((value) => <ListBox.Item key={value} id={`choice:${value}`} textValue={String(value)}>{String(value)}</ListBox.Item>)}</ListBox></Select.Popover></Select>} />
    </section>
    {focused && data && <Disclosure className="erp-panel"><Disclosure.Heading><Disclosure.Trigger>计算依据与数据说明<Disclosure.Indicator /></Disclosure.Trigger></Disclosure.Heading><Disclosure.Content><Disclosure.Body className="space-y-3"><dl className="grid gap-3 sm:grid-cols-2">{[
      ['计算时间', meta.computed_at ?? meta.calculated_at ?? meta.calculatedAt], ['口径版本', meta.rubric_version], ['金额单位', optionalRecord(meta.currency).display ?? 'CNY'], ['经营日期', `${query.wStart || '不限'} ~ ${query.wEnd || '不限'}（含截止日）`],
      ['源数据覆盖', `${text(optionalRecord(meta.window).coverage_first_day)} ~ ${text(optionalRecord(meta.window).coverage_last_day)}`], ['汇率快照', optionalRecord(meta.fx).snapshot_id ?? optionalRecord(meta.priceFx).snapshotId], ['汇率时间', optionalRecord(meta.fx).as_of_at ?? optionalRecord(meta.fx).as_of], ['成本基准', optionalRecord(meta.priceCost).basisFingerprint],
    ].map(([label, value]) => <div key={String(label)}><dt className="erp-table-meta">{String(label)}</dt><dd className="break-all">{text(value)}</dd></div>)}</dl>
      {Array.isArray(meta.warnings) && meta.warnings.length > 0 && <div><h3 className="font-medium">数据提示</h3><ul className="list-inside list-disc">{meta.warnings.map((warning, index) => <li key={index}>{typeof warning === 'string' ? warning : text(optionalRecord(warning).message ?? optionalRecord(warning).detail ?? optionalRecord(warning).code)}</li>)}</ul></div>}
      <p>当前指标与预计结果均使用服务端计算值；分页和排序不改变汇总范围。预测样本窗口独立于经营日期。</p>
    </Disclosure.Body></Disclosure.Content></Disclosure>}
    {drill && createPortal(<DrillDetails key={drill.row.spu_pk} root={root} row={drill.row} meta={meta} enums={enums.data ?? {}} start={query.wStart} end={query.wEnd} cache={cache.current} fence={detailFence} onClose={closeDrill} />, drill.host)}
    <Modal.Backdrop isOpen={Boolean(image)} onOpenChange={(open) => { if (!open) setImage(undefined); }}><Modal.Container size="lg"><Modal.Dialog><Modal.CloseTrigger aria-label="关闭图片" /><Modal.Header><Modal.Heading>商品图片</Modal.Heading></Modal.Header><Modal.Body>{image && <img src={image} alt="商品主图放大" className="max-h-[70vh] max-w-full object-contain" />}</Modal.Body></Modal.Dialog></Modal.Container></Modal.Backdrop>
    <Modal.Backdrop isOpen={Boolean(shops.data && !shop)} isDismissable={false}><Modal.Container><Modal.Dialog><Modal.Header><Modal.Heading>请选择店铺</Modal.Heading></Modal.Header><Modal.Body><p>{query.shopPk ? '原店铺不可用，请重新选择。' : '请先选择当前经营店铺。'}</p><div id="shop-modal-list" className="max-h-[50vh] space-y-2 overflow-y-auto">{shops.data?.length ? shops.data.map((row) => <Button className="h-auto w-full justify-start py-3 whitespace-normal" key={row.id} variant="secondary" onPress={() => changeShop(row.id)}><span className="min-w-0 break-words text-left">{displayShopName(row, row.shop_id)}<span className="block break-all text-xs">{row.shop_id}</span></span></Button>) : <p>暂无可用店铺。</p>}</div></Modal.Body></Modal.Dialog></Modal.Container></Modal.Backdrop>
  </div>;
}
export default function ProfitabilityPage(props: PageProps) { return <ProfitabilityContent key={`${props.bootstrap.rootPath}:${props.bootstrap.pageId}`} {...props} />; }

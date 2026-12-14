import { useEffect, useRef, useState } from 'react';
import { toast } from '@heroui/react';
import { useOperationToast } from '../../shared/operation-toast';
import { displayForecastQuality } from '../../shared/forecast-quality';
import { pathFor } from '../../shared/api/paths';
import { optionalRecord, text, type ProfitRow, type RecordValue } from './contracts';
import { displayPercent, displayValue, modelProfitHint, modelProfitLabel, priceValue } from './Summary';
import '../../../../tts_erp_v2/static/vendor/tabulator.min.css';

// Tabulator 6.3.1, MIT, already vendored by this project. The official React
// integration initializes a table inside an empty ref; no wrapper owns page state.
// https://www.tabulator.info/docs/6.x/react/ · https://github.com/olifolkerd/tabulator
interface Cell { getValue(): unknown; getData(): ProfitRow; getField(): string }
interface Row { getData(): ProfitRow }
interface Table {
  on(name: string, handler: (...args: any[]) => void): void;
  updateData(rows: ProfitRow[]): Promise<unknown>;
  replaceData(rows: ProfitRow[]): Promise<unknown>; setSort(sorters: { column: string; dir: string }[]): void;
  getColumns(): { getDefinition(): { field?: string }; show(): void; hide(): void }[];
  updateColumnDefinition(field: string, definition: Record<string, unknown>): Promise<unknown>;
  getRows(): Row[]; getSelectedRows(): Row[]; selectRow(rows: Row[]): void; deselectRow(rows: Row[]): void;
  destroy(): void;
}
type Constructor = new (host: HTMLElement, options: Record<string, unknown>) => Table;
declare global { interface Window { Tabulator?: Constructor } }
const scripts = new Map<string, Promise<Constructor>>();
function loadTable(root: string): Promise<Constructor> {
  if (window.Tabulator) return Promise.resolve(window.Tabulator);
  const url = pathFor(root, '/static/vendor/tabulator.min.js'); const existing = scripts.get(url); if (existing) return existing;
  const promise = new Promise<Constructor>((resolve, reject) => {
    const script = document.createElement('script'); script.src = url; script.async = true;
    script.onload = () => { if (window.Tabulator) resolve(window.Tabulator); else { scripts.delete(url); script.remove(); reject(new Error('表格组件不可用')); } };
    script.onerror = () => { scripts.delete(url); script.remove(); reject(new Error('表格组件加载失败，请刷新重试')); }; document.head.appendChild(script);
  }); scripts.set(url, promise); return promise;
}
export const columns = [
  ['广告消耗', 'spend'], ['广告实际ROI', 'ad_system_actual_roi'], ['广告保本ROI', 'ad_system_breakeven_roi'], ['总单量', 'total_orders'], ['净利润', 'net_profit'], ['有效单量', 'effective_order_count'], ['单量有效率%', 'effective_order_rate'], ['全损率%', 'strict_full_loss_rate'], ['取消率%', 'cancel_rate'], ['有效销售', 'effective_sales'],
] as const;
const priceGroups = [['采购价', 'purchase', 'purchasePrice'], ['销售价', 'originalSale', 'originalSalePrice'], ['实付价', 'paid', 'paidPrice']] as const;
export function sortLabel(field: string, modelProfit = false): string { if (modelProfit && field === 'net_profit') return modelProfitLabel; const metric = columns.find(([, key]) => key === field); if (metric) return metric[0]; if (field === 'roi_real') return '实际ROI'; for (const [label, , prefix] of priceGroups) { if (field === `${prefix}Mean`) return `${label}平均值`; if (field === `${prefix}Median`) return `${label}中位数`; } return field; }
export function ProfitabilityTable({ root, rows, sort, order, prices, showShops = false, modelProfit = false, meta, selected, onSelect, onSort, onZoom }: {
  root: string; rows: ProfitRow[]; sort: string; order: 'asc' | 'desc'; prices: boolean; showShops?: boolean; modelProfit?: boolean;
  meta: RecordValue; selected: readonly string[]; onSelect: (spuId: string, selected: boolean) => void;
  onSort: (sort: string, order: 'asc' | 'desc') => void; onZoom: (url: string) => void;
}) {
  const notify = useOperationToast();
  const host = useRef<HTMLDivElement>(null); const table = useRef<Table | undefined>(undefined);
  const suppress = useRef(false); const [ready, setReady] = useState(false); const [failed, setFailed] = useState('');
  const [attempt, setAttempt] = useState(0);
  const state = useRef({ rows, sort, order, prices, showShops, meta, selected, notify, onSelect, onSort, onZoom }); state.current = { rows, sort, order, prices, showShops, meta, selected, notify, onSelect, onSort, onZoom };
  // 勾选状态由页面持有（跨翻页累积），表格只负责把当前已加载行的勾选与它对齐。
  const previewBatch = useRef<unknown>(null);
  const syncSelection = useRef<() => void>(() => {});
  const frozenWidth = (width: number) => width < 600 ? Math.max(100, Math.min(160, width - 156)) : 280;
  useEffect(() => {
    let current = true; let dispose = () => {}; const element = host.current!; const handled = new WeakSet<Event>();
    void loadTable(root).then((Tabulator) => {
      if (!current) return;
      setFailed('');
      const copyId = async (value: string) => { try { await navigator.clipboard.writeText(value); state.current.notify.success('已复制'); } catch { state.current.notify.failure('复制失败', '请手动选择 ID'); } };
      const product = (cell: Cell) => {
        const row = cell.getData(); const wrap = document.createElement('div'); wrap.className = 'erp-profit-product';
        if (row.main_image_url) { const zoom = document.createElement('button'); zoom.type = 'button'; zoom.dataset.zoom = row.main_image_url; zoom.setAttribute('aria-label', `放大图片 ${row.spu_id}`); const image = document.createElement('img'); image.src = row.main_image_url; image.alt = ''; image.width = 48; image.height = 48; image.onerror = () => { image.hidden = true; zoom.textContent = '无主图'; }; zoom.append(image); wrap.append(zoom); }
        else { const missing = document.createElement('span'); missing.className = 'erp-profit-no-image'; missing.textContent = '无主图'; wrap.append(missing); }
        const facts = document.createElement('div'); facts.className = 'erp-profit-product-facts'; const label = document.createElement('span'); label.className = 'erp-profit-title'; label.textContent = row.title ?? row.spu_id; label.title = label.textContent;
        const id = document.createElement('span'); id.className = 'erp-table-id'; id.textContent = row.spu_id;
        // 单行复制：只复制服务端返回的 spu_id 原文，不发请求；阻止冒泡以免触发行点击。
        const copy = document.createElement('button'); copy.type = 'button'; copy.className = 'erp-copy-id'; copy.textContent = '复制'; copy.dataset.copy = row.spu_id; copy.setAttribute('aria-label', `复制商品 ID ${row.spu_id}`);
        copy.addEventListener('click', (event) => { event.stopPropagation(); void copyId(row.spu_id); });
        const idRow = document.createElement('div'); idRow.className = 'erp-profit-id-row'; idRow.append(id, copy); facts.append(idRow);
        facts.append(label);
        if (state.current.showShops) { const shop = document.createElement('span'); shop.className = 'erp-table-meta'; shop.textContent = text(row.shop_name ?? row.shop_id); facts.append(shop); }
        const presentation = optionalRecord(state.current.meta.presentation); const flags: [boolean, string, string, unknown][] = [[row.status === 'ACTIVATE', 'listed', '已上架', undefined], [row.uses_default_unit_cost === true, 'missing-cost', '缺成本', presentation.default_cost_alert_message], [optionalRecord(row.ad_delivery).code === 'active', 'ad-delivery', '投广中', undefined]];
        const tags = document.createElement('div'); tags.className = 'erp-profit-flags'; for (const [show, key, textValue, tip] of flags) if (show) { const span = document.createElement('span'); span.dataset.flag = key; span.textContent = textValue; if (tip) span.title = text(tip); tags.append(span); }
        facts.append(tags); wrap.append(facts); return wrap;
      };
      const formatter = (cell: Cell) => {
        const row = cell.getData();
        const field = cell.getField();
        const output = document.createElement('span');
        if (field === 'net_profit' && row.profit_status === 'loss') output.className = 'text-danger';
        output.textContent = ['effective_order_rate', 'cancel_rate', 'strict_full_loss_rate'].includes(field)
          ? displayPercent(cell.getValue())
          : `${field === 'ad_system_breakeven_roi' && row.ad_system_breakeven_roi_status === 'estimated_known_costs' && cell.getValue() != null ? '≈' : ''}${displayValue(cell.getValue())}`;
        const quality = modelProfit && field === 'net_profit' ? displayForecastQuality(row.forecast_quality) : undefined;
        if (quality) {
          output.title = quality.detail;
          for (const line of [quality.coverage, quality.estimated, quality.missing].filter(Boolean)) {
            const note = document.createElement('small');
            note.className = 'block whitespace-normal text-xs ' + (line === quality.missing ? 'font-semibold text-danger' : 'text-muted');
            note.textContent = line;
            output.append(note);
          }
        }
        return output;
      };
      const instance = new Tabulator(element, {
        // 原生复选框负责勾选；普通行点击只处理主图放大，不改变导出集合。
        index: 'spu_pk', selectableRows: 'highlight',
        columns: [{ title: '', field: 'pick', width: 44, minWidth: 44, maxWidth: 44, frozen: true, headerSort: false, resizable: false, hozAlign: 'center', headerHozAlign: 'center', formatter: 'rowSelection', titleFormatter: 'rowSelection' }, { title: '商品', field: 'spu_id', frozen: true, width: frozenWidth(element.clientWidth), minWidth: 100, widthShrink: 0, variableHeight: true, headerSort: false, formatter: product },
          ...columns.map(([title, field]) => ({
            title, field, minWidth: 96, hozAlign: 'right', headerHozAlign: 'right', headerSort: true, formatter,
            ...(modelProfit && field === 'net_profit' ? { title: modelProfitLabel, minWidth: 152, variableHeight: true, headerTooltip: modelProfitHint } : {}),
          })),
          ...priceGroups.map(([title, metric]) => ({ title, headerHozAlign: 'center', columns: ['mean', 'median'].map((kind) => ({ title: kind === 'mean' ? '平均值' : '中位数', field: `priceStats.${metric}.${kind}`, minWidth: 96, visible: state.current.prices, hozAlign: 'right', headerHozAlign: 'right', headerSort: true, formatter: (cell: Cell) => priceValue(cell.getValue(), metric === 'purchase' && optionalRecord(optionalRecord(cell.getData().priceStats)[metric]).estimated === true) })) }))],
        data: [], layout: 'fitColumns', renderVertical: 'basic', maxHeight: 'min(72vh, 880px)', sortMode: 'remote', columnDefaults: { headerWordWrap: true, vertAlign: 'middle' }, placeholder: '暂无商品',
      }); table.current = instance;
      let syncing = false;
      const applySelection = () => {
        syncing = true;
        const wanted = new Set(state.current.selected);
        const currentRows = instance.getSelectedRows();
        const kept = new Set(currentRows.map((item) => item.getData().spu_id));
        for (const item of currentRows) if (!wanted.has(item.getData().spu_id)) instance.deselectRow([item]);
        const missing = instance.getRows().filter((item) => wanted.has(item.getData().spu_id) && !kept.has(item.getData().spu_id));
        if (missing.length) instance.selectRow(missing);
        syncing = false;
      };
      syncSelection.current = applySelection;
      instance.on('rowSelected', (row: Row) => { if (!syncing) state.current.onSelect(row.getData().spu_id, true); });
      instance.on('rowDeselected', (row: Row) => { if (!syncing) state.current.onSelect(row.getData().spu_id, false); });
      instance.on('tableBuilt', () => { if (current) { setReady(true); applySelection(); } });
      instance.on('rowClick', (event: Event) => {
        if (handled.has(event)) return; handled.add(event);
        if (event.target instanceof Element && event.target.closest('[tabulator-field="pick"]')) return;
        const target = event.target instanceof Element ? event.target.closest<HTMLElement>('[data-zoom]') : null;
        if (target) state.current.onZoom(target.dataset.zoom!);
      });
      instance.on('dataSorting', (sorters: { field: string; dir: string }[]) => {
        if (suppress.current) return; const sorter = sorters[0]; if (!sorter) return;
        let field = sorter.field; for (const [, metric, prefix] of priceGroups) for (const kind of ['mean', 'median']) if (field === `priceStats.${metric}.${kind}`) field = prefix + (kind === 'mean' ? 'Mean' : 'Median');
        const direction = sorter.dir === 'desc' ? 'desc' : 'asc'; if (field === state.current.sort && direction === state.current.order) return;
        setTimeout(() => { if (current) state.current.onSort(field, direction); }, 0);
      });
      // Make library column headers keyboard sortable using the same remote-state path.
      element.addEventListener('keydown', keyboard);
      function keyboard(event: KeyboardEvent) { if (event.key !== 'Enter' && event.key !== ' ') return; const target = event.target instanceof Element ? event.target : null; if (target?.closest('input, button')) return; if (target?.closest('.tabulator-col[tabulator-field]')) { event.preventDefault(); (target.closest('.tabulator-col') as HTMLElement).click(); } }
      instance.on('renderComplete', () => { for (const column of element.querySelectorAll<HTMLElement>('.tabulator-col[tabulator-field]')) { if (!['spu_id', 'pick'].includes(column.getAttribute('tabulator-field') ?? '')) { column.tabIndex = 0; column.setAttribute('role', 'columnheader'); } } });
      let width = frozenWidth(element.clientWidth);
      const resize = new ResizeObserver(() => { const next = frozenWidth(element.clientWidth); if (next !== width) { width = next; void instance.updateColumnDefinition('spu_id', { width: next }).catch(() => {}); } }); resize.observe(element);
      dispose = () => { resize.disconnect(); element.removeEventListener('keydown', keyboard); };
    }).catch((error: unknown) => { if (current) setFailed(error instanceof Error ? error.message : '表格加载失败'); });
    return () => { current = false; syncSelection.current = () => {}; dispose(); table.current?.destroy(); table.current = undefined; setReady(false); };
  }, [root, attempt, modelProfit]);
  useEffect(() => {
    if (!ready || !table.current) return;
    const instance = table.current;
    const previous = previewBatch.current;
    previewBatch.current = meta.forecast_pending ? meta.batch : null;
    // Only patch an already rendered preview of this exact page and row order.
    // A null-to-null profit does not trigger Tabulator's formatter. Rebuild
    // that page so new coverage warnings are visible even without a value.
    if (previous && previous === meta.batch && !meta.forecast_pending && rows.length && rows.every(row => row.net_profit != null)) {
      const visible = instance.getRows();
      if (visible.length === rows.length && visible.every((row, i) => row.getData().spu_pk === rows[i].spu_pk)) {
        void instance.updateData(rows).then(() => syncSelection.current()).catch(() => setFailed('表格更新失败，请刷新重试'));
        return;
      }
    }
    suppress.current = true;
    let field = sort; for (const [, metric, prefix] of priceGroups) for (const kind of ['mean', 'median']) if (sort === prefix + (kind === 'mean' ? 'Mean' : 'Median')) field = `priceStats.${metric}.${kind}`;
    instance.setSort(field === 'roi_real' ? [] : [{ column: field, dir: order }]); suppress.current = false;
    for (const column of instance.getColumns()) { const key = column.getDefinition().field; if (key?.startsWith('priceStats.')) { if (prices) column.show(); else column.hide(); } }
    void instance.replaceData(rows).then(() => { setFailed(''); syncSelection.current(); }).catch(() => setFailed('表格更新失败，请刷新重试'));
  }, [ready, rows, sort, order, prices]);
  // 外部清空或恢复选择时（页面持有累积勾选）重新对齐已加载行。
  useEffect(() => { syncSelection.current(); }, [selected]);
  // 表格脚本加载/数据更新失败的提示统一走 toast，重试入口放在 toast 的 action 上。
  useEffect(() => {
    if (!failed) return;
    let id = '';
    id = toast.danger('商品经营明细加载失败', { description: failed, timeout: 0, actionProps: { children: '重试', onPress: () => { toast.close(id); setAttempt((value) => value + 1); } } });
    return () => { toast.close(id); };
  }, [failed]);
  return <div id="rows" ref={host} className="erp-profit-grid" role="grid" aria-label="SPU 盈利明细表" />;
}

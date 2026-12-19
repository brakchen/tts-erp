import { memo, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { Button, Checkbox, Table, Tooltip } from '@heroui/react';
import { TableLayout, Virtualizer } from 'react-aria-components/Virtualizer';
import { useOperationToast } from '../../shared/operation-toast';
import { displayForecastQuality } from '../../shared/forecast-quality';
import { optionalRecord, text, type ProfitRow, type RecordValue } from './contracts';
import { displayPercent, displayValue, HintValue, modelProfitHint, modelProfitLabel, priceValue } from './Summary';

// 勾选列与商品列必须常驻并压在数据列之上：布局把 isSticky 的列加入常驻集合（横向滚动不卸载）并给外壳 z-index 2。
// 渲染器会把这些外壳渲染成 position: sticky，而行组外壳是 overflow: hidden，sticky 不生效，
// profitability.css 把外壳改回绝对定位并按 --spu-scroll-x 平移，钉在表格左边缘。
class PinnedColumnsLayout extends TableLayout<unknown> {
  // 参数类型与基类 GridNode<unknown> 兼容：colIndex 在库里是 number | null | undefined。
  protected isStickyColumn(node: { key?: unknown; colIndex?: number | null; index?: number | null }): boolean {
    const index = node.colIndex ?? node.index;
    return node.key === 'pick' || node.key === 'spu_id' || index === 0 || index === 1;
  }
}

export const columns = [
  ['广告消耗', 'spend'], ['广告实际ROI', 'ad_system_actual_roi'], ['广告保本ROI', 'ad_system_breakeven_roi'], ['总单量', 'total_orders'], ['当前净利润', 'current_net_profit'], ['净利润', 'net_profit'], ['退款率%', 'refund_rate'], ['有效单量', 'effective_order_count'], ['单量有效率%', 'effective_order_rate'], ['全损率%', 'strict_full_loss_rate'], ['取消率%', 'cancel_rate'], ['有效销售', 'effective_sales'],
] as const;
const priceGroups = [['采购价', 'purchase', 'purchasePrice'], ['销售价', 'originalSale', 'originalSalePrice'], ['实付价', 'paid', 'paidPrice']] as const;
export function sortLabel(field: string, modelProfit = false): string { if (modelProfit && field === 'net_profit') return modelProfitLabel; const metric = columns.find(([, key]) => key === field); if (metric) return metric[0]; if (field === 'roi_real') return '实际ROI'; for (const [label, , prefix] of priceGroups) { if (field === `${prefix}Mean`) return `${label}平均值`; if (field === `${prefix}Median`) return `${label}中位数`; } return field; }

type Props = {
  toggle?: (id: string, active: boolean, shopPk?: string) => void; saving?: boolean; denied?: ReadonlySet<string>;
  rows: ProfitRow[]; sort: string; order: 'asc' | 'desc'; prices: boolean; showShops?: boolean; modelProfit?: boolean;
  meta: RecordValue; selected: readonly string[]; onSelect: (spuId: string, selected: boolean) => void;
  onSort: (sort: string, order: 'asc' | 'desc') => void; onZoom: (url: string) => void;
};

function Product({ row, showShops, meta, onZoom, toggle, saving }: Pick<Props, 'showShops' | 'meta' | 'onZoom' | 'toggle' | 'saving'> & { row: ProfitRow }) {
  const notify = useOperationToast();
  const [failedUrl, setFailedUrl] = useState<string>();
  const url = row.main_image_url;
  const presentation = optionalRecord(meta.presentation);
  const flags: [boolean, string, string, unknown][] = [
    [row.refund_rate_alert === true, 'refund', '退款率偏高', presentation.refund_rate_alert_message],
    [row.hasActivity === false, 'idle', '当期无活动', undefined],
    [row.status === 'ACTIVATE', 'listed', '已上架', undefined],
    [row.uses_default_unit_cost === true, 'missing-cost', '缺成本', presentation.default_cost_alert_message],
    [optionalRecord(row.ad_delivery).code === 'active', 'ad-delivery', '投广中', undefined],
  ];
  async function copyId() {
    try { await navigator.clipboard.writeText(row.spu_id); notify.success('已复制'); }
    catch { notify.failure('复制失败', '请手动选择 ID'); }
  }
  const image = url && failedUrl !== url
      ? <button type="button" aria-label={`放大图片 ${row.spu_id}`} onClick={() => onZoom(url)}>
          <img src={url} alt="" width={48} height={48} loading="lazy" onError={() => setFailedUrl(url)} />
        </button>
      : <span className="erp-profit-no-image">无主图</span>;
  return <div className="erp-profit-product">
    {toggle ? <div className="erp-product-media">
      <Button size="sm" variant="ghost" aria-pressed={row.isFocused === true} isDisabled={saving}
        aria-description={showShops ? text(row.shop_name ?? row.shop_id) : '本店共享'} aria-label={`${row.isFocused ? '取消关注' : '关注'} ${row.title || row.spu_id}`}
        onPress={() => toggle(row.spu_id, row.isFocused === true, showShops ? row.shopPk : undefined)}>{row.isFocused ? '★' : '☆'}</Button>
      {image}
    </div> : row.isFocused ? <div className="erp-product-media"><span aria-label="已关注" role="img">★</span>{image}</div> : image}
    <div className="erp-profit-product-facts">
      <div className="erp-profit-id-row">
        <span className="erp-table-id">{row.spu_id}</span>
        <Button size="sm" variant="ghost" className="erp-copy-id" aria-label={`复制商品 ID ${row.spu_id}`} onPress={copyId}>复制</Button>
      </div>
      <HintValue label="商品标题" summary={row.title ?? row.spu_id} className="erp-profit-title" textTrigger>{row.title ?? row.spu_id}</HintValue>
      {showShops && <span className="erp-table-meta">{text(row.shop_name ?? row.shop_id)}</span>}
      <div className="erp-profit-flags">{flags.map(([show, key, label, tip]) => show &&
        <span key={key} data-flag={key}>{tip
          ? <HintValue label={label} summary={text(tip)}>{label}</HintValue>
          : label}</span>)}</div>
    </div>
  </div>;
}

function Metric({ row, field, modelProfit }: { row: ProfitRow; field: string; modelProfit: boolean }) {
  const value = row[field];
  const estimated = field === 'ad_system_breakeven_roi' && row.ad_system_breakeven_roi_status === 'estimated_known_costs' && value != null;
  const percent = ['refund_rate', 'effective_order_rate', 'cancel_rate', 'strict_full_loss_rate'].includes(field);
  const quality = modelProfit && field === 'net_profit' ? displayForecastQuality(row.forecast_quality) : undefined;
  const displayed = `${estimated ? '≈' : ''}${percent ? displayPercent(value) : displayValue(value)}`;
  const danger = (field === 'net_profit' && row.profit_status === 'loss') || (field === 'current_net_profit' && String(value).startsWith('-'));
  return <span className={danger ? 'text-danger' : undefined}>
    {quality ? <HintValue label="预测净利润" summary={quality.detail} className={danger ? 'text-danger' : undefined}>{displayed}</HintValue> : displayed}
    {quality && [quality.coverage, quality.estimated, quality.missing].map(line => line &&
      <small key={line} className={'block whitespace-normal text-xs ' + (line === quality.missing ? 'font-semibold text-danger' : 'text-muted')}>{line}</small>)}
  </span>;
}

const priceColumns = priceGroups.flatMap(([label, metric, prefix]) =>
  (['mean', 'median'] as const).map(kind => ({
    field: `priceStats.${metric}.${kind}`, sortKey: prefix + (kind === 'mean' ? 'Mean' : 'Median'),
    title: label + (kind === 'mean' ? '平均值' : '中位数'), metric, kind,
  })));

function visibleColumns(modelProfit: boolean, prices: boolean) {
  const metrics = columns.map(([title, field]) => ({
    field, sortKey: field, title: modelProfit && field === 'net_profit' ? modelProfitLabel : title,
  }));
  return prices ? [...metrics, ...priceColumns] : metrics;
}

const RowDetails = memo(function RowDetails({ row, visible, showShops, modelProfit, meta, onZoom, toggle, saving }: {
  row: ProfitRow; visible: ReturnType<typeof visibleColumns>; showShops?: boolean; modelProfit: boolean;
  meta: RecordValue; onZoom: (url: string) => void; toggle?: Props['toggle']; saving?: boolean;
}) {
  return <>
    <Table.Cell data-field="spu_id" className="erp-table-cell erp-profit-frozen">
      <Product toggle={toggle} saving={saving} row={row} showShops={showShops} meta={meta} onZoom={onZoom} />
    </Table.Cell>
    {visible.map(col => {
      const stats = 'metric' in col ? optionalRecord(optionalRecord(row.priceStats)[col.metric]) : {};
      return <Table.Cell key={col.field} data-field={col.field} className="erp-table-cell erp-table-number">
        {'metric' in col ? priceValue(stats[col.kind], col.metric === 'purchase' && stats.estimated === true)
          : <Metric row={row} field={col.field} modelProfit={modelProfit} />}
      </Table.Cell>;
    })}
  </>;
});

type SelectionStore = ReturnType<typeof createSelectionStore>;
function createSelectionStore(initial: readonly string[]) {
  let selected = new Set(initial);
  const listeners = new Set<() => void>();
  const notify = () => { for (const listener of listeners) listener(); };
  return {
    has(id: string) { return selected.has(id); },
    count(ids: readonly string[]) { return ids.filter(id => selected.has(id)).length; },
    subscribe(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener); }; },
    replace(ids: readonly string[]) { selected = new Set(ids); notify(); },
    update(id: string, picked: boolean) {
      const next = new Set(selected);
      if (picked) next.add(id); else next.delete(id);
      selected = next; notify();
    },
  };
}

function SelectionCheckbox({ id, store, onChange }: { id: string; store: SelectionStore; onChange: (next: boolean) => void }) {
  const picked = useSyncExternalStore(store.subscribe, () => store.has(id));
  return <Checkbox slot={null} aria-label={`导出选择 ${id}`} isSelected={picked} onChange={onChange}>
    <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
  </Checkbox>;
}

function SelectionHeader({ ids, store, onChange }: { ids: readonly string[]; store: SelectionStore; onChange: (next: boolean) => void }) {
  const count = useSyncExternalStore(store.subscribe, () => store.count(ids));
  const all = count > 0 && count === ids.length;
  const partial = count > 0 && count < ids.length;
  return (
    <Checkbox slot={null} aria-label="全选本页商品" isDisabled={!ids.length} isSelected={all} isIndeterminate={partial} onChange={onChange}>
      <Checkbox.Content>
        <Checkbox.Control>
          <Checkbox.Indicator />
        </Checkbox.Control>
      </Checkbox.Content>
    </Checkbox>
  );
}

export function ProfitabilityTable({ toggle, saving, denied, rows, sort, order, prices, showShops, modelProfit = false, meta, selected, onSelect, onSort, onZoom }: Props) {
  // Selection is keyed by export ID across pages. Only change IDs on this page.
  const ids = [...new Set(rows.map(row => row.spu_id))];
  const selection = useMemo(() => createSelectionStore(selected), []);
  useEffect(() => { selection.replace(selected); }, [selection, selected]);
  const anchor = useRef<string | undefined>(undefined);
  const shiftClick = useRef(false);
  useEffect(() => { anchor.current = undefined; }, [rows]);
  useEffect(() => { if (!selected.length) anchor.current = undefined; }, [selected]);
  const latest = useRef({ onSelect, onSort, onZoom, toggle }); latest.current = { onSelect, onSort, onZoom, toggle };
  function updateSelection(id: string, picked: boolean) { selection.update(id, picked); latest.current.onSelect(id, picked); }
  function changeRowSelection(id: string, next: boolean) {
    const from = anchor.current;
    const ranged = shiftClick.current && from !== undefined && ids.includes(from);
    shiftClick.current = false;
    anchor.current = id;
    if (!ranged) { updateSelection(id, next); return; }
    const start = ids.indexOf(from);
    const end = ids.indexOf(id);
    for (const rangeId of ids.slice(Math.min(start, end), Math.max(start, end) + 1)) {
      if (!selection.has(rangeId)) updateSelection(rangeId, true);
    }
  }
  const visible = useMemo(() => visibleColumns(modelProfit, prices), [modelProfit, prices]);
  const host = useRef<HTMLDivElement>(null);
  const [productWidth, setProductWidth] = useState(280);
  useEffect(() => {
    const element = host.current!;
    const resize = () => setProductWidth(element.clientWidth < 600 ? Math.max(100, Math.min(160, element.clientWidth - 156)) : 280);
    const observer = new ResizeObserver(resize); observer.observe(element); resize();
    return () => observer.disconnect();
  }, []);
  const stableToggle = useMemo(() => toggle ? (id: string, active: boolean, shopPk?: string) => latest.current.toggle!(id, active, shopPk) : undefined, [toggle !== undefined]);
  const stableZoom = useMemo(() => (url: string) => latest.current.onZoom(url), []);
  return useMemo(() => <Table variant="secondary" className="erp-table">
    <Table.ScrollContainer ref={host} id="rows" className="erp-table-scroll erp-profit-grid" role="region" aria-label="商品明细表格滚动区域" tabIndex={0}>
      <Virtualizer layout={PinnedColumnsLayout} layoutOptions={{ rowHeight: productWidth < 280 ? 134 : 112, headingHeight: 64 }}>
      <Table.Content aria-label="SPU 盈利明细表" className="erp-table-content w-full"
        style={{ maxHeight: 'min(72vh, 880px)', overflow: 'auto', scrollPaddingTop: 64 }}
        onScroll={event => event.currentTarget.style.setProperty('--spu-scroll-x', `${event.currentTarget.scrollLeft}px`)}
        sortDescriptor={{ column: sort, direction: order === 'asc' ? 'ascending' : 'descending' }}
        onSortChange={({ column, direction }) => latest.current.onSort(String(column), direction === 'ascending' ? 'asc' : 'desc')}>
        <Table.Header className="erp-table-head">
          <Table.Column id="pick" width={44} minWidth={44} className="erp-table-column erp-profit-pick">
            <SelectionHeader ids={ids} store={selection} onChange={next => ids.forEach(id => { if (selection.has(id) !== next) updateSelection(id, next); })} />
          </Table.Column>
          <Table.Column id="spu_id" width={productWidth} isRowHeader className="erp-table-column erp-profit-frozen">商品</Table.Column>
          {visible.map(({ field, title, sortKey }, index) =>
            <Table.Column key={field} id={sortKey} width={index === visible.length - 1 ? '1fr' : modelProfit && field === 'net_profit' ? 152 : 96} minWidth={modelProfit && field === 'net_profit' ? 152 : 96} data-field={field} allowsSorting className="erp-table-column">
              {({ sortDirection }) => {
                const hint = modelProfit && field === 'net_profit'
                  ? optionalRecord(meta.reportScope).kind === 'focused' ? '按整单分摊贡献，仅扣该商品广告费' : modelProfitHint
                  : undefined;
                const header = <Table.SortableColumnHeader className="erp-table-action justify-end gap-1" sortDirection={sortDirection} aria-description={hint}>
                  <span>{title}</span>
                </Table.SortableColumnHeader>;
                return hint ? <Tooltip>{header}<Tooltip.Content className="erp-value-tooltip">{hint}</Tooltip.Content></Tooltip> : header;
              }}
            </Table.Column>)}
        </Table.Header>
        <Table.Body className="erp-table-body" items={rows} dependencies={[visible, showShops, modelProfit, meta, stableToggle, saving, denied, onZoom]}>
          {row => <Table.Row key={row.spu_pk} id={row.spu_pk} className="erp-table-row" style={{ width: 'inherit', height: 'inherit' }} onClickCapture={event => {
            shiftClick.current = event.shiftKey;
            if (!event.shiftKey || (event.target instanceof Element && event.target.closest('.erp-profit-pick'))) return;
            event.preventDefault(); event.stopPropagation(); changeRowSelection(row.spu_id, true);
          }}>
            <Table.Cell className="erp-table-cell erp-profit-pick" focusMode="child" onClickCapture={event => { shiftClick.current = event.shiftKey; }}>
              <SelectionCheckbox id={row.spu_id} store={selection} onChange={next => changeRowSelection(row.spu_id, next)} />
            </Table.Cell>
            <RowDetails row={row} visible={visible} showShops={showShops} modelProfit={modelProfit} meta={meta} onZoom={stableZoom} toggle={stableToggle} saving={saving || (showShops && !!row.shopPk && denied?.has(row.shopPk))} />
          </Table.Row>}
        </Table.Body>
      </Table.Content>
      </Virtualizer>
    </Table.ScrollContainer>
  </Table>, [rows, sort, order, visible, showShops, modelProfit, meta, stableToggle, saving, denied, stableZoom, selection, productWidth]);
}

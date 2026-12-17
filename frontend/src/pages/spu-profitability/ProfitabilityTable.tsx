import { useEffect, useRef, useState } from 'react';
import { Button, Checkbox, Table, Tooltip } from '@heroui/react';
import { useOperationToast } from '../../shared/operation-toast';
import { displayForecastQuality } from '../../shared/forecast-quality';
import { optionalRecord, text, type ProfitRow, type RecordValue } from './contracts';
import { displayPercent, displayValue, HintValue, modelProfitHint, modelProfitLabel, priceValue } from './Summary';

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

export function ProfitabilityTable({ toggle, saving, denied, rows, sort, order, prices, showShops, modelProfit = false, meta, selected, onSelect, onSort, onZoom }: Props) {
  // Selection is keyed by export ID across pages. Only change IDs on this page.
  const picked = new Set(selected);
  const ids = [...new Set(rows.map(row => row.spu_id))];
  const count = ids.filter(id => picked.has(id)).length;
  const anchor = useRef<string | undefined>(undefined);
  const shiftClick = useRef(false);
  useEffect(() => { anchor.current = undefined; }, [rows]);
  useEffect(() => { if (!selected.length) anchor.current = undefined; }, [selected]);
  function changeRowSelection(id: string, next: boolean) {
    const from = anchor.current;
    const ranged = shiftClick.current && from !== undefined && ids.includes(from);
    shiftClick.current = false;
    anchor.current = id;
    if (!ranged) { onSelect(id, next); return; }
    const start = ids.indexOf(from);
    const end = ids.indexOf(id);
    for (const rangeId of ids.slice(Math.min(start, end), Math.max(start, end) + 1)) {
      if (!picked.has(rangeId)) onSelect(rangeId, true);
    }
  }
  const metrics = columns.map(([title, field]) => ({
    field, sortKey: field, title: modelProfit && field === 'net_profit' ? modelProfitLabel : title,
  }));
  const visible = prices ? [...metrics, ...priceColumns] : metrics;
  return <Table variant="secondary" className="erp-table">
    <Table.ScrollContainer id="rows" className="erp-table-scroll erp-profit-grid" role="region" aria-label="商品明细表格滚动区域" tabIndex={0}>
      <Table.Content aria-label="SPU 盈利明细表" className="erp-table-content w-full"
        sortDescriptor={{ column: sort, direction: order === 'asc' ? 'ascending' : 'descending' }}
        onSortChange={({ column, direction }) => onSort(String(column), direction === 'ascending' ? 'asc' : 'desc')}>
        <Table.Header className="erp-table-head">
          <Table.Column id="pick" className="erp-table-column erp-profit-pick">
            <Checkbox slot={null} aria-label="全选本页商品" isDisabled={!ids.length} isSelected={count > 0 && count === ids.length}
              isIndeterminate={count > 0 && count < ids.length}
              onChange={next => ids.forEach(id => { if (picked.has(id) !== next) onSelect(id, next); })}>
              <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
            </Checkbox>
          </Table.Column>
          <Table.Column id="spu_id" isRowHeader className="erp-table-column erp-profit-frozen">商品</Table.Column>
          {visible.map(({ field, title, sortKey }) =>
            <Table.Column key={field} id={sortKey} data-field={field} allowsSorting className="erp-table-column">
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
        <Table.Body className="erp-table-body">
          {rows.map(row => <Table.Row key={row.spu_pk} id={row.spu_pk} className="erp-table-row">
            <Table.Cell className="erp-table-cell erp-profit-pick" focusMode="child" onClickCapture={event => { shiftClick.current = event.shiftKey; }}>
              <Checkbox slot={null} aria-label={`导出选择 ${row.spu_id}`} isSelected={picked.has(row.spu_id)} onChange={next => changeRowSelection(row.spu_id, next)}>
                <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
              </Checkbox>
            </Table.Cell>
            <Table.Cell data-field="spu_id" className="erp-table-cell erp-profit-frozen">
              <Product toggle={toggle} saving={saving || (showShops && !!row.shopPk && denied?.has(row.shopPk))} row={row} showShops={showShops} meta={meta} onZoom={onZoom} />
            </Table.Cell>
            {visible.map(col => {
              const stats = 'metric' in col ? optionalRecord(optionalRecord(row.priceStats)[col.metric]) : {};
              return <Table.Cell key={col.field} data-field={col.field} className="erp-table-cell erp-table-number">
                {'metric' in col ? priceValue(stats[col.kind], col.metric === 'purchase' && stats.estimated === true)
                  : <Metric row={row} field={col.field} modelProfit={modelProfit} />}
              </Table.Cell>;
            })}
          </Table.Row>)}
        </Table.Body>
      </Table.Content>
    </Table.ScrollContainer>
  </Table>;
}

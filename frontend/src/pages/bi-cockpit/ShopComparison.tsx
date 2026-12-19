import { useEffect, useRef, useState } from 'react';
import { Button, Modal, Table, Tooltip, toast } from '@heroui/react';
import { requestJson } from '../../shared/api/client';
import { errorCopy } from '../../shared/api/error-copy';
import { withinRequestLifetime } from '../../shared/api/request-lifetime';
import { coverageHint, decodeForecastQuality, displayForecastQuality, type ForecastQuality } from '../../shared/forecast-quality';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import { ComparisonSkeleton } from './LoadingSkeleton';
import { forecastProfitNote, formatValue, metrics, valueOf, type Comparison, type ComparisonRow, type Metric, type Period } from './comparison';

const columns = Object.keys(metrics) as Metric[];
// 虚拟化表格按 1fr 均分列宽；金额与 ROI 不换行，需要最小宽度，避免压到相邻列。
const metricMinWidths: Partial<Record<Metric, number>> = {
  gmv: 128, breakeven: 96, ads: 112, procurement: 112, cost: 112, profit: 112, forecast: 120,
};

function missingDetails(row: ComparisonRow) {
  return [
    row.missingSales && `本期有 ${row.missingSales} 条明细缺少销售单价或件数`,
    row.unlinkedLines && `本期有 ${row.unlinkedLines} 条明细未关联商品`,
    row.missingLossQuantities && `本期有 ${row.missingLossQuantities} 条取消全损明细缺少件数`,
  ].filter(Boolean);
}

function ForecastQualityHint({ quality }: { quality: ForecastQuality }) {
  const [open, setOpen] = useState(false);
  const displayed = displayForecastQuality(quality);
  if (!displayed) return null;
  const lines = [displayed.detail, [displayed.coverage, displayed.estimated].filter(Boolean).join(' · '), displayed.missing].filter(Boolean);
  const tone = quality.missing_count > 0 ? 'text-danger' : quality.estimated_count > 0 ? 'text-warning' : 'text-muted';
  const alert = quality.missing_count > 0 || quality.estimated_count > 0;
  return <>
    <Tooltip delay={240} closeDelay={100} isDisabled={open}>
      <Button size="sm" variant="ghost" className={`h-4 min-w-0 shrink-0 cursor-help items-center justify-center px-0 align-middle ${tone}`}
        aria-label={`预测净利覆盖情况：${lines.join('；')}`} aria-haspopup="dialog" onPress={() => setOpen(true)}>
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
          {alert
            ? <><path d="M8 2.3 14.3 13H1.7L8 2.3Z" strokeLinejoin="round" /><path d="M8 6.3v3.1M8 11.2v.2" strokeLinecap="round" /></>
            : <><circle cx="8" cy="8" r="6" /><path d="M8 7.2v3.3M8 5.2v.2" strokeLinecap="round" /></>}
        </svg>
      </Button>
      <Tooltip.Content placement="top" className="max-w-[min(20rem,calc(100vw-32px))] px-3 py-2 text-sm leading-relaxed whitespace-normal">
        <div className="grid gap-1 text-left">
          <span>{displayed.detail}</span>
          <span>{[displayed.coverage, displayed.estimated].filter(Boolean).join(' · ')}</span>
          {displayed.missing && <span className="font-semibold text-danger">{displayed.missing}</span>}
          <span className="text-muted">{coverageHint}</span>
        </div>
      </Tooltip.Content>
    </Tooltip>
    {open && <Modal.Backdrop isOpen onOpenChange={setOpen}>
      <Modal.Container><Modal.Dialog>
        <Modal.CloseTrigger aria-label="关闭预测净利覆盖说明" />
        <Modal.Header><Modal.Heading>预测净利覆盖情况</Modal.Heading></Modal.Header>
        <Modal.Body className="space-y-2 text-sm">
          {lines.map(line => <p key={line} className={line === displayed.missing ? 'font-semibold text-danger' : undefined}>{line}</p>)}
          <p className="text-muted">{coverageHint}</p>
        </Modal.Body>
      </Modal.Dialog></Modal.Container>
    </Modal.Backdrop>}
  </>;
}

interface ShopComparisonProps {
  rootPath: string;
  /** 未指定绝对日期时使用的预设周期。 */
  period: Period;
  /** 自选区间或「今天」锁定的越南日期。 */
  range: { start: string; end: string } | null;
  /** 选中的店铺；null 为全部店铺。对比接口不支持单店过滤，命中时只展示总计行与该店行。 */
  shopPk: number | null;
  /** 页面级「查询」的重取信号。 */
  refresh: number;
}

export default function ShopComparison({ rootPath, period, range, shopPk, refresh }: ShopComparisonProps) {
  const [revision, setRevision] = useState(0);
  const [data, setData] = useState<Comparison>();
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const lastRowCount = useRef(4);
  useEffect(() => {
    let current = true;
    const controller = new AbortController();
    setLoading(true);
    setFailed(false);
    const loadingToast = toast('正在读取店铺对比', { isLoading: true, timeout: 0 });
    let failure: string | undefined;
    const params = new URLSearchParams();
    if (range) {
      params.set('start_date', range.start);
      params.set('end_date', range.end);
    } else {
      params.set('period', period);
    }
    withinRequestLifetime(controller, signal =>
      requestJson<Comparison>(rootPath, '/v2/bi/shop-comparison?' + params.toString(), { signal }))
      .then(({ data: response }) => {
        if (!Array.isArray(response?.rows)) throw new Error('invalid response');
        for (const row of response.rows) decodeForecastQuality(row.forecast_quality);
        if (current) {
          lastRowCount.current = response.rows.length;
          setData(response);
        }
      }).catch((err: unknown) => {
        if (!current) return;
        setData(undefined);
        setFailed(true);
        failure = toast.danger('店铺对比读取失败', {
          description: errorCopy(err),
          timeout: 0, actionProps: { children: '重新读取', onPress: () => setRevision(v => v + 1) },
        });
      }).finally(() => {
        toast.close(loadingToast);
        if (current) setLoading(false);
      });
    return () => { current = false; controller.abort(); toast.close(loadingToast); if (failure) toast.close(failure); };
  }, [rootPath, period, range, refresh, revision]);
  return <ComparisonTable data={data} shopPk={shopPk} loading={loading} failed={failed} rowCount={lastRowCount.current} />;
}

export function ComparisonTable({ data, shopPk, loading, failed, rowCount = 4 }: {
  data?: Comparison; shopPk: number | null; loading: boolean; failed: boolean; rowCount?: number;
}) {
  // 选中单店时只保留总计行与该店行（纯展示过滤；服务端始终返回全店矩阵）。
  const rows = data?.rows.filter(row => shopPk === null || row.shopPk === null || row.shopPk === shopPk) ?? [];
  // 表格是纯展示：缺失提示按可见店铺逐行列出，不依赖选中店铺之外的行。
  const notes = data ? rows.flatMap(row => {
    const missing = missingDetails(row);
    return missing.length > 0 ? [`${row.name}：${missing.join('，')}，受影响的指标显示为 —。`] : [];
  }) : [];
  return <section aria-label="店铺经营对比" className="min-w-0 space-y-3">
    <h2 className="text-lg font-semibold">店铺经营对比</h2>
    <div aria-busy={loading} className="grid min-w-0 gap-3">
      {loading || failed ? <ComparisonSkeleton rowCount={rowCount} isLoading={loading} /> : data && rows.length === 0 && <p>当前没有可展示的店铺</p>}
      {!loading && data && rows.length > 0 && <>
        <VirtualizedTable
          variant="secondary"
          className="erp-table"
          aria-label="店铺各项指标的本期值"
          contentClassName="w-full min-w-[69rem] whitespace-nowrap text-center text-sm tabular-nums"
          scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': '店铺经营对比表格滚动区域', tabIndex: 0 }}
        >
          <Table.Header className="bg-default/40 text-center">
            <Table.Column isRowHeader minWidth={136} className="bg-surface px-2">店铺</Table.Column>
            {columns.map(k => <Table.Column key={k} minWidth={metricMinWidths[k]} className="px-2 py-2">{metrics[k]}</Table.Column>)}
          </Table.Header>
          <Table.Body>{rows.map(row => <Table.Row key={row.shopPk ?? 'all'} id={row.shopPk ?? 'all'} className={'border-t border-default ' + (row.shopPk === null ? 'bg-default/30 font-semibold' : '')}>
            {/* 单元格宽度跟随列布局：不设 max-w，否则列比它宽时单元格填不满，表头与数据格宽度不一致。 */}
            <Table.Cell className="truncate bg-surface px-2 text-left"><span className="block truncate" title={row.name}>{row.name}</span></Table.Cell>
            {columns.map(k => {
              const n = valueOf(row.current[k]);
              return <Table.Cell key={k} className="px-2 py-0.5 leading-tight">
                <span className="inline-flex items-center justify-center gap-1 align-middle">
                  <span className={n !== null && n < 0 ? 'text-danger' : ''}>{formatValue(n, k)}</span>
                  {k === 'forecast' && row.forecast_quality && <ForecastQualityHint quality={row.forecast_quality} />}
                </span>
              </Table.Cell>;
            })}</Table.Row>)}</Table.Body>
        </VirtualizedTable>
        <details className="text-sm text-muted"><summary className="cursor-pointer">查看指标口径</summary>
          <p>{forecastProfitNote}</p>
          <p>采购成本：出单件数 × 所属商品维护价，缺价按 {data.defaultPurchaseUnitCost} 元/件。</p>
          <p>总成本：采购成本 + 取消全损货本 + 广告成本。</p>
        </details>
        {notes.map(note => <p key={note} className="text-xs text-muted">{note}</p>)}
      </>}
    </div>
  </section>;
}

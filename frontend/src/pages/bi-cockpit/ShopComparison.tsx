import Hint from './Hint';
import { useEffect, useRef, useState } from 'react';
import { toast } from '@heroui/react';
import { requestJson } from '../../shared/api/client';
import { errorCopy } from '../../shared/api/error-copy';
import { withinRequestLifetime } from '../../shared/api/request-lifetime';
import { decodeForecastQuality, displayForecastQuality } from '../../shared/forecast-quality';
import { ComparisonSkeleton } from './LoadingSkeleton';
import { forecastProfitNote, formatValue, metrics, valueOf, type Comparison, type ComparisonRow, type Metric, type Period } from './comparison';

const columns = Object.keys(metrics) as Metric[];

function missingDetails(row: ComparisonRow) {
  return [
    row.missingSales && `本期有 ${row.missingSales} 条明细缺少销售单价或件数`,
    row.unlinkedLines && `本期有 ${row.unlinkedLines} 条明细未关联商品`,
    row.missingLossQuantities && `本期有 ${row.missingLossQuantities} 条取消全损明细缺少件数`,
  ].filter(Boolean);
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
    <h1 className="text-lg font-semibold">店铺经营对比</h1>
    <div aria-busy={loading} className="grid min-w-0 gap-3">
      {loading || failed ? <ComparisonSkeleton rowCount={rowCount} isLoading={loading} /> : data && rows.length === 0 && <p>当前没有可展示的店铺</p>}
      {!loading && data && rows.length > 0 && <>
        <div className="erp-table erp-table-scroll" tabIndex={0} role="region" aria-label="店铺经营对比表格滚动区域">
          <table className="w-full whitespace-nowrap text-center text-sm tabular-nums">
            <caption className="sr-only">店铺各项指标的本期值</caption>
            <thead className="bg-default/40 text-center"><tr><th scope="col" className="sticky left-0 z-10 bg-surface px-2">店铺</th>
              {columns.map(k => <th scope="col" key={k} className="px-2 py-2">{k === 'forecast' ? <Hint label={metrics[k]} detail={forecastProfitNote} /> : metrics[k]}</th>)}</tr></thead>
            <tbody>{rows.map(row => <tr key={row.shopPk ?? 'all'} className={'border-t border-default ' + (row.shopPk === null ? 'bg-default/30 font-semibold' : '')}>
              <th scope="row" className="sticky left-0 z-10 max-w-36 truncate bg-surface px-2 text-left" title={row.name}>{row.name}</th>
              {columns.map(k => {
                const n = valueOf(row.current[k]);
                const quality = k === 'forecast' ? displayForecastQuality(row.forecast_quality) : undefined;
                return <td key={k} className="px-2 py-0.5 leading-tight">
                  <span title={k === 'procurement' ? `出单件数 × 所属商品维护价，缺价按 ${data.defaultPurchaseUnitCost} 元/件` : k === 'cost' ? '采购成本 + 取消全损货本 + 广告成本' : undefined} className={n !== null && n < 0 ? 'text-danger' : ''}>{quality
                    ? <Hint label={formatValue(n, k)} detail={[row.name + ' · 预测净利', quality.detail, quality.estimated, quality.missing].filter(Boolean).join('\n')} />
                    : formatValue(n, k)}</span>
                  {quality?.missing && <span className="block text-xs font-normal text-muted">{[quality.coverage, quality.estimated].filter(Boolean).join(' · ')}</span>}
                  {quality?.missing && <span className="block text-xs font-semibold text-danger">{quality.missing}</span>}
                </td>;
              })}</tr>)}</tbody>
          </table>
        </div>
        {notes.map(note => <p key={note} className="text-xs text-muted">{note}</p>)}
      </>}
    </div>
  </section>;
}

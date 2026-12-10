import { useEffect, useRef, useState } from 'react';
import { Button, Card, toast } from '@heroui/react';
import { ApiError, requestJson } from '../../shared/api/client';
import ComparisonCharts from './ComparisonCharts';
import { ComparisonSkeleton } from './LoadingSkeleton';
import { displayDifference, formatValue, metrics, presets, valueOf, type Comparison, type Metric, type Period } from './comparison';

const columns = Object.keys(metrics) as Metric[];

function missingDetails(period: string, sales: number | null, unlinked: number | null, losses: number | null) {
  return [
    sales && `${period}有 ${sales} 条明细缺少销售单价或件数`,
    unlinked && `${period}有 ${unlinked} 条明细未关联商品`,
    losses && `${period}有 ${losses} 条取消全损明细缺少件数`,
  ].filter(Boolean);
}

export default function ShopComparison({ rootPath }: { rootPath: string }) {
  const [period, setPeriod] = useState<Period>('week');
  const [metric, setMetric] = useState<Metric | null>(null);
  const [shop, setShop] = useState<number | null>(null);
  const tableRef = useRef<HTMLTableElement>(null);
  const [revision, setRevision] = useState(0);
  const [data, setData] = useState<Comparison>();
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    if (metric === null) return;
    function clearSelection(event: MouseEvent) {
      if (event.target instanceof Element && event.target.closest('[data-comparison-charts]')) return;
      const button = event.target instanceof Element ? event.target.closest('button') : null;
      if (button && tableRef.current?.contains(button)) return;
      setMetric(null);
      setShop(null);
    }
    document.addEventListener('click', clearSelection);
    return () => document.removeEventListener('click', clearSelection);
  }, [metric]);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    const loadingToast = toast('正在读取店铺对比', { isLoading: true, timeout: 0 });
    let failure: string | undefined;
    requestJson<Comparison>(rootPath, '/v2/bi/shop-comparison?period=' + period, { signal: controller.signal })
      .then(({ data: response }) => {
        if (!Array.isArray(response.rows)) throw new Error('invalid response');
        if (!controller.signal.aborted) setData(response);
      }).catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setData(undefined);
        failure = toast.danger('店铺对比读取失败', {
          description: err instanceof ApiError ? 'HTTP ' + err.status : '响应不可用',
          timeout: 0, actionProps: { children: '重新读取', onPress: () => setRevision(v => v + 1) },
        });
      }).finally(() => {
        toast.close(loadingToast);
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => { controller.abort(); toast.close(loadingToast); if (failure) toast.close(failure); };
  }, [rootPath, period, revision]);
  const selected = data?.rows.find(r => r.shopPk === shop) ?? data?.rows[0];
  const missing = selected ? [
    ...missingDetails('本期', selected.missingSales, selected.unlinkedLines, selected.missingLossQuantities),
    ...missingDetails('上期', selected.previousMissingSales, selected.previousUnlinkedLines, selected.previousMissingLossQuantities),
  ] : [];
  const estimated = selected ? [
    selected.defaultPriceLines && `本期 ${selected.defaultPriceLines} 条`,
    selected.previousDefaultPriceLines && `上期 ${selected.previousDefaultPriceLines} 条`,
  ].filter(Boolean) : [];
  return <Card aria-label="店铺经营对比" className="min-w-0"><Card.Content className="min-w-0 gap-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h1 className="text-lg font-semibold">店铺经营对比</h1>
      <div className="flex flex-wrap gap-1" aria-label="对比周期">
        {(Object.keys(presets) as Period[]).map(p => <Button key={p} size="sm" variant={p === period ? 'primary' : 'ghost'}
          aria-pressed={p === period} onPress={() => setPeriod(p)}>{presets[p]}</Button>)}
      </div>
    </div>
    <div aria-busy={loading} className="grid min-w-0 gap-3">
      {loading ? <ComparisonSkeleton rowCount={data?.rows.length} /> : data && !selected && <p>当前没有可展示的店铺</p>}
      {!loading && data && selected && <>
        <div className="max-w-full overflow-x-auto rounded-lg border border-default">
          <table ref={tableRef} className="w-full whitespace-nowrap text-right text-sm tabular-nums">
            <caption className="sr-only">店铺各项指标，本期值及所选指标较上期的差额</caption>
            <thead className="bg-default/40 text-center"><tr><th scope="col" className="sticky left-0 z-10 bg-surface px-2">店铺</th>
              {columns.map(k => <th scope="col" key={k}><button type="button" aria-pressed={k === metric}
                className={'w-full px-2 py-2 text-center ' + (metric === k ? 'text-accent' : '')}
                onClick={() => setMetric(k)}>{metrics[k]}</button></th>)}</tr></thead>
            <tbody>{data.rows.map(row => <tr key={row.shopPk ?? 'all'} className={'border-t border-default ' + (row.shopPk === null ? 'bg-default/30 font-semibold' : '')}>
              <th scope="row" className="sticky left-0 z-10 max-w-36 truncate bg-surface px-2 text-left" title={row.name}>{row.name}</th>
              {columns.map(k => {
                const n = valueOf(row.current[k]);
                const delta = displayDifference(row, k);
                return <td key={k} className={k === metric ? 'bg-accent/5' : ''}><button type="button"
                  aria-label={row.name + ' ' + metrics[k]} aria-pressed={selected === row && metric === k}
                  className={'w-full px-2 py-0.5 text-right leading-tight ' + (selected === row && metric === k ? 'rounded outline-1 -outline-offset-1 outline-accent' : '')}
                  onClick={() => { setShop(row.shopPk); setMetric(k); }}>
                  <span title={k === 'procurement' ? `出单件数 × 所属商品维护价，缺价按 ${data.defaultPurchaseUnitCost} 元/件` : k === 'cost' ? '采购成本 + 取消全损货本 + 广告成本' : undefined} className={n !== null && n < 0 ? 'text-danger' : ''}>{formatValue(n, k)}</span>
                  {metric === k && period !== 'all' && <small className="block text-xs leading-tight text-muted">{formatValue(delta, k, true)}</small>}
                </button></td>;
              })}</tr>)}</tbody>
          </table>
        </div>
        {estimated.length > 0 && <p className="text-xs text-muted">{selected.name} · {estimated.join('、')}明细按 {data.defaultPurchaseUnitCost} 元/件估算采购成本。</p>}
        {missing.length > 0 && <p className="text-xs text-muted">{selected.name}：{missing.join('，')}，受影响的指标和差额显示为 —。</p>}
        <ComparisonCharts rows={data.rows} row={selected} metric={metric ?? 'profit'} all={period === 'all'} />
      </>}
    </div>
  </Card.Content></Card>;
}

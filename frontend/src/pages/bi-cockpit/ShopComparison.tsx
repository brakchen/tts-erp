import { useEffect, useRef, useState } from 'react';
import { Button, Input, Label, TextField, toast } from '@heroui/react';
import { requestJson } from '../../shared/api/client';
import { errorCopy } from '../../shared/api/error-copy';
import { withinRequestLifetime } from '../../shared/api/request-lifetime';
import { ComparisonSkeleton } from './LoadingSkeleton';
import { formatValue, metrics, presets, valueOf, type Comparison, type ComparisonRow, type Metric, type Period } from './comparison';

const columns = Object.keys(metrics) as Metric[];

function missingDetails(row: ComparisonRow) {
  return [
    row.missingSales && `本期有 ${row.missingSales} 条明细缺少销售单价或件数`,
    row.unlinkedLines && `本期有 ${row.unlinkedLines} 条明细未关联商品`,
    row.missingLossQuantities && `本期有 ${row.missingLossQuantities} 条取消全损明细缺少件数`,
  ].filter(Boolean);
}

export default function ShopComparison({ rootPath }: { rootPath: string }) {
  const [period, setPeriod] = useState<Period>('week');
  // 自选时间：改日期只动草稿，点「查询」才提交；appliedRange 非空时覆盖预设周期。
  const [appliedRange, setAppliedRange] = useState<{ start: string; end: string } | null>(null);
  const [draftRange, setDraftRange] = useState({ start: '', end: '' });
  const [dateError, setDateError] = useState('');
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
    if (appliedRange) {
      params.set('start_date', appliedRange.start);
      params.set('end_date', appliedRange.end);
    } else {
      params.set('period', period);
    }
    withinRequestLifetime(controller, signal =>
      requestJson<Comparison>(rootPath, '/v2/bi/shop-comparison?' + params.toString(), { signal }))
      .then(({ data: response }) => {
        if (!Array.isArray(response?.rows)) throw new Error('invalid response');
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
  }, [rootPath, period, appliedRange, revision]);
  // 校验提示走 toast；输入保留，修正后再点「查询」。
  useEffect(() => {
    if (!dateError) return;
    const id = toast.warning(dateError, { description: '输入已保留，修正日期后点击查询。', timeout: 0 });
    return () => { toast.close(id); };
  }, [dateError]);
  const applyCustomRange = () => {
    if (!draftRange.start || !draftRange.end) {
      setDateError('请选择开始日期和结束日期');
      return;
    }
    if (draftRange.start > draftRange.end) {
      setDateError('开始日期不能晚于结束日期');
      return;
    }
    setDateError('');
    setAppliedRange({ start: draftRange.start, end: draftRange.end });
  };
  // 预设周期与自选时间互斥：点预设即放弃自选区间，自选生效时预设全部不高亮。
  const usePreset = (next: Period) => {
    setPeriod(next);
    setAppliedRange(null);
    setDraftRange({ start: '', end: '' });
    setDateError('');
  };
  // 表格是纯展示：估算与缺失提示按店铺逐行列出，不再依赖选中店铺。
  const notes = data ? data.rows.flatMap(row => {
    const missing = missingDetails(row);
    return [
      row.defaultPriceLines ? `${row.name} · 本期 ${row.defaultPriceLines} 条明细按 ${data.defaultPurchaseUnitCost} 元/件估算采购成本。` : null,
      missing.length > 0 ? `${row.name}：${missing.join('，')}，受影响的指标显示为 —。` : null,
    ].filter((note): note is string => note !== null);
  }) : [];
  return <section aria-label="店铺经营对比" className="min-w-0 space-y-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h1 className="text-lg font-semibold">店铺经营对比</h1>
      <div className="flex flex-wrap items-center gap-3">
        <div role="group" aria-label="自选时间" className="flex flex-wrap items-center gap-2">
          <span className="text-sm text-muted">自选时间</span>
          <TextField className="w-36">
            <Label className="sr-only">自选开始日期</Label>
            <Input className="h-9 w-full" type="date" aria-label="自选开始日期" aria-invalid={!!dateError} value={draftRange.start}
              onChange={(event) => { setDraftRange((value) => ({ ...value, start: event.target.value })); setDateError(''); }} />
          </TextField>
          <span aria-hidden="true" className="text-sm text-muted">至</span>
          <TextField className="w-36">
            <Label className="sr-only">自选结束日期</Label>
            <Input className="h-9 w-full" type="date" aria-label="自选结束日期" aria-invalid={!!dateError} value={draftRange.end}
              onChange={(event) => { setDraftRange((value) => ({ ...value, end: event.target.value })); setDateError(''); }} />
          </TextField>
          {/* 页面下方筛选卡已有同名的「查询」；可访问名带上上下文，避免两处互相误伤。 */}
          <Button size="sm" aria-label="查询自选时间" onPress={applyCustomRange}>查询</Button>
        </div>
        <div className="flex flex-wrap gap-1" aria-label="对比周期">
          {(Object.keys(presets) as Period[]).map(p => <Button key={p} size="sm"
            variant={appliedRange === null && p === period ? 'primary' : 'ghost'}
            aria-pressed={appliedRange === null && p === period} onPress={() => usePreset(p)}>{presets[p]}</Button>)}
        </div>
      </div>
    </div>
    <div aria-busy={loading} className="grid min-w-0 gap-3">
      {loading || failed ? <ComparisonSkeleton rowCount={lastRowCount.current} isLoading={loading} /> : data && data.rows.length === 0 && <p>当前没有可展示的店铺</p>}
      {!loading && data && data.rows.length > 0 && <>
        <div className="erp-table erp-table-scroll" tabIndex={0} role="region" aria-label="店铺经营对比表格滚动区域">
          <table className="w-full whitespace-nowrap text-right text-sm tabular-nums">
            <caption className="sr-only">店铺各项指标的本期值</caption>
            <thead className="bg-default/40 text-center"><tr><th scope="col" className="sticky left-0 z-10 bg-surface px-2">店铺</th>
              {columns.map(k => <th scope="col" key={k} className="px-2 py-2">{metrics[k]}</th>)}</tr></thead>
            <tbody>{data.rows.map(row => <tr key={row.shopPk ?? 'all'} className={'border-t border-default ' + (row.shopPk === null ? 'bg-default/30 font-semibold' : '')}>
              <th scope="row" className="sticky left-0 z-10 max-w-36 truncate bg-surface px-2 text-left" title={row.name}>{row.name}</th>
              {columns.map(k => {
                const n = valueOf(row.current[k]);
                return <td key={k} className="px-2 py-0.5 leading-tight">
                  <span title={k === 'procurement' ? `出单件数 × 所属商品维护价，缺价按 ${data.defaultPurchaseUnitCost} 元/件` : k === 'cost' ? '采购成本 + 取消全损货本 + 广告成本' : undefined} className={n !== null && n < 0 ? 'text-danger' : ''}>{formatValue(n, k)}</span>
                </td>;
              })}</tr>)}</tbody>
          </table>
        </div>
        {notes.map(note => <p key={note} className="text-xs text-muted">{note}</p>)}
      </>}
    </div>
  </section>;
}

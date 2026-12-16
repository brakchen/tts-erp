import { useEffect, useState } from 'react';
import { Button, Card, Chip, Input, Label, ListBox, Select, TextField, toast } from '@heroui/react';
import { ApiError, requestJson, scheduleReadDelay } from '../../shared/api/client';
import { errorCopy } from '../../shared/api/error-copy';
import { withinRequestLifetime } from '../../shared/api/request-lifetime';
import { openDatePicker } from '../../shared/date-input';
import { reportingDate, formatReportingTimestamp, REPORTING_TIME_LABEL } from '../../shared/reporting-time';
import { decodeOutstandingProfit, type ForecastRun, type OutstandingProfitSnapshot, type ShopOption } from './contracts';
import { ComparisonSkeleton } from './LoadingSkeleton';
import ForecastTables from './ForecastTables';
import ShopPicker from './ShopPicker';

interface Query {
  day: string;
  shopPk: number | null;
  runId: string | null;
}

function time(value: string) {
  return formatReportingTimestamp(value).slice(0, 16);
}

function basis(run: ForecastRun) {
  return run.isIntraday ? '盘中' : run.isOfficial ? '正式' : run.valuationBasis === 'restated' ? '重估' : '离线';
}

function BatchPicker({ snapshot, disabled, onChange }: {
  snapshot: OutstandingProfitSnapshot;
  disabled: boolean;
  onChange: (runId: string | null) => void;
}) {
  return <Select aria-label="预测批次" isDisabled={disabled} className="min-w-0 max-w-full"
    value={snapshot.run?.runId ?? 'official'}
    onChange={key => { if (typeof key === 'string') onChange(key === 'official' ? null : key); }}>
    <Label>预测批次</Label>
    <Select.Trigger className="h-11 w-full"><Select.Value /><Select.Indicator /></Select.Trigger>
    <Select.Popover><ListBox>
      {!snapshot.runs.some(run => run.isOfficial) &&
        <ListBox.Item id="official" textValue="当日正式批次">当日正式批次</ListBox.Item>}
      {snapshot.runs.map(run => {
        const label = [basis(run), time(run.createdAt), run.runId.slice(0, 8)].join(' · ');
        return <ListBox.Item key={run.runId} id={run.runId} textValue={label}>{label}</ListBox.Item>;
      })}
    </ListBox></Select.Popover>
  </Select>;
}

function Snapshot({ data }: { data: OutstandingProfitSnapshot }) {
  const { run, asOfDate, knownAt } = data;
  if (!run) {
    return <div className="py-6 text-center">
      <h2 className="font-semibold">{asOfDate} · 当前店铺范围暂无{asOfDate === reportingDate(new Date()) ? '盘中' : '正式'}预测</h2>
      <p className="mt-1 text-sm text-muted">{data.runs.length > 0
        ? '可在预测批次中选择盘中、离线或重估结果。' : '该日没有可用批次，可切换日期或店铺。'}</p>
    </div>;
  }
  return <>
    <div className="grid gap-1">
      <div className="flex flex-wrap items-center gap-2">
        <Chip variant="soft" size="sm" color={run.isOfficial ? 'success' : 'warning'}>
          <Chip.Label>{basis(run)}批次</Chip.Label>
        </Chip>
        <strong>{asOfDate} {run.isIntraday ? '越南盘中' : '越南日末'} · V15</strong>
        <span className="text-sm text-muted">覆盖 {data.rows.length} 家店铺 · 仅汇总本批次可见店铺</span>
      </div>
      <p className="text-sm text-muted">
        生成于 {time(run.createdAt)} · 成本截至 {time(run.costAsOf)} · 结算核对截至 {time(knownAt)} · {REPORTING_TIME_LABEL}
      </p>
      {!run.isOfficial && !run.isIntraday && <p className="text-sm">{run.valuationBasis === 'restated'
        ? '本批次按后补成本重估，原正式预测保持不变。' : '本批次仅供离线复盘。'}</p>}
    </div>
    <ForecastTables snapshot={data} />
  </>;
}

export default function OutstandingProfit({ rootPath, shops, initialShopPk }: {
  rootPath: string;
  shops: ShopOption[];
  initialShopPk: number | null;
}) {
  const [query, setQuery] = useState<Query>({ day: '', shopPk: initialShopPk, runId: null });
  const [draftShop, setDraftShop] = useState(initialShopPk);
  const [draftDay, setDraftDay] = useState<string | null>(null);
  const [snapshot, setSnapshot] = useState<OutstandingProfitSnapshot>();
  const [loading, setLoading] = useState(true);
  const [blocked, setBlocked] = useState(false);
  const [dateError, setDateError] = useState(false);

  useEffect(() => {
    if (!dateError) return;
    const id = toast.warning('请选择越南收盘日期，或直接选择昨日收盘', { timeout: 0 });
    return () => { toast.close(id); };
  }, [dateError]);

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    let stopDelay: (() => void) | undefined;
    let failure: string | undefined;
    const params = new URLSearchParams();
    if (query.day) params.set('as_of_date', query.day);
    if (query.shopPk !== null) params.set('shop_pk', String(query.shopPk));
    if (query.runId) params.set('run_id', query.runId);
    const path = '/v2/bi/outstanding-profit' + (params.size ? '?' + params : '');
    const progress = toast('正在读取未结清利润', { isLoading: true, timeout: 0 });
    setLoading(true);
    setSnapshot(undefined);
    withinRequestLifetime(controller, signal => requestJson<unknown>(rootPath, path, { signal }))
      .then(({ data }) => {
        if (!active) return;
        const result = decodeOutstandingProfit(data);
        if ((query.day && query.day !== result.asOfDate)
          || (query.runId ? query.runId !== result.run?.runId : result.run && !result.run.isOfficial && !result.run.isIntraday)
          || (query.shopPk !== null && result.rows.some(row => row.shopPk !== query.shopPk))) {
          throw new Error('预测结果与筛选范围不符');
        }
        setSnapshot(result);
        setDraftDay(day => day ?? result.asOfDate);
      })
      .catch((error: unknown) => {
        if (!active) return;
        const delay = error instanceof ApiError ? (error.retryAfter ?? 0) * 1000 : 0;
        if (delay > 0) {
          setBlocked(true);
          stopDelay = scheduleReadDelay(() => setBlocked(false), delay);
        }
        failure = toast.danger('未结清利润读取失败', {
          description: errorCopy(error), timeout: 0,
          actionProps: delay > 0 ? undefined : { children: '重试', onPress: () => setQuery({ ...query }) },
        });
      }).finally(() => {
        toast.close(progress);
        if (active) setLoading(false);
      });
    return () => {
      active = false;
      controller.abort();
      stopDelay?.();
      toast.close(progress);
      if (failure) toast.close(failure);
    };
  }, [rootPath, query]);

  const changed = draftDay !== snapshot?.asOfDate || query.shopPk !== draftShop;
  const submit = () => {
    if (draftDay === '') {
      setDateError(true);
      return;
    }
    setQuery({ day: draftDay ?? '', shopPk: draftShop, runId: changed ? null : query.runId });
  };
  // 日期快捷按钮直接按目标日期查询，只应用自身日期并保留已生效店铺筛选，
  // 不改动未提交的店铺草稿；目标日期离开当前快照时重设不再适用的批次。
  const applyShortcut = (day: string | null) => {
    if (blocked) return;
    setDateError(false);
    setDraftDay(day);
    const targetDay = day ?? '';
    setQuery({
      day: targetDay,
      shopPk: query.shopPk,
      runId: targetDay === snapshot?.asOfDate ? query.runId : null,
    });
  };

  return <section className="grid min-w-0 gap-5" aria-label="未结清利润">
    <Card>
      <Card.Content>
        <div className="flex flex-wrap items-end gap-3">
          <ShopPicker shops={shops.filter(shop => shop.platform === 'tiktok')} shopPk={draftShop} onChange={setDraftShop} />
          <TextField className="min-w-36">
            <Label>越南收盘日期</Label>
            <Input type="date" fullWidth className="h-11 min-w-0" value={draftDay ?? ''}
              aria-invalid={dateError} onClick={openDatePicker} onChange={event => { setDateError(false); setDraftDay(event.target.value); }} />
          </TextField>
          <Button isDisabled={blocked} onPress={submit}>查询</Button>
          <Button variant="secondary" isDisabled={blocked} onPress={() => applyShortcut(null)}>昨日收盘</Button>
          <Button variant="secondary" isDisabled={blocked} onPress={() => applyShortcut(reportingDate(new Date()))}>今日动态预测</Button>
          {snapshot && snapshot.runs.length > 0 && <BatchPicker snapshot={snapshot} disabled={changed || blocked}
            onChange={runId => setQuery({ ...query, day: snapshot.asOfDate, runId })} />}
        </div>
      </Card.Content>
    </Card>
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
      <h2 className="text-lg font-semibold">未结清利润</h2>
      <p className="mt-1 text-sm text-muted">
        从创建日起计入所有尚未结清的订单，跨日不可累加。贡献利润以人民币计，未扣广告与固定费用。
      </p>
    </div>
    <div className="grid min-w-0 gap-4" aria-busy={loading}>
      {snapshot ? <Snapshot data={snapshot} /> : <ComparisonSkeleton isLoading={loading} />}
    </div>
  </section>;
}

import { withinRequestLifetime } from '../../shared/api/request-lifetime';
import { openDatePicker } from '../../shared/date-input';
import { ForecastSources } from '../../shared/ForecastSources';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Button, Card, Input, Label, Tabs, TextField, toast } from '@heroui/react';
import ShopPicker from './ShopPicker';
import OutstandingProfit from './OutstandingProfit';
import { ApiError, requestJson, scheduleReadDelay } from '../../shared/api/client';
import type { PageProps } from '../../shared/contracts';
import { ComparisonTable } from './ShopComparison';
import CockpitTrend from './CockpitTrend';
import CockpitRoiTrend from './CockpitRoiTrend';
import { CockpitSkeleton } from './LoadingSkeleton';
import { presets, presetToRange, type Period } from './comparison';
import {
  decodeBusiness, decodeRoi,
  decodeShopOptions,

  type ShopOption,
} from './contracts';

function readFailure(error: unknown): string {
  if (!(error instanceof ApiError)) return '网络或响应不可用，请手动重试';
  const label = {
    401: '会话已失效，请重新登录',
    403: '无权限读取经营数据',
    422: '参数或日期范围不合法',
    429: '请求过于频繁，等待结束后请手动重试',
    503: '汇率或数据暂不可用，请稍后重试',
  }[error.status] ?? '读取失败，请手动重试';
  return `${label}（HTTP ${error.status}）`;
}

function resolvePreset(period: Period) {
  return { period, range: presetToRange(period) };
}

export default function BiCockpit({ bootstrap }: PageProps) {
  const [preset, setPreset] = useState(() => resolvePreset('week'));
  const [draftPeriod, setDraftPeriod] = useState<Period | null>('week');
  const [appliedRange, setAppliedRange] = useState<{ start: string; end: string } | null>(null);
  // 「全部时间」由服务端确定历史起点，保持自选输入为空。
  const [draftRange, setDraftRange] = useState(() => preset.range ?? { start: '', end: '' });
  const [dateError, setDateError] = useState('');
  const [shopPk, setShopPk] = useState<number | null>(null);
  const [draftShopPk, setDraftShopPk] = useState<number | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [payload, setPayload] = useState<ReturnType<typeof decodeBusiness>>();
  const [roi, setRoi] = useState<ReturnType<typeof decodeRoi>>();
  const [roiError, setRoiError] = useState('');
  const [roiRetry, setRoiRetry] = useState(0);
  const [businessRetry, setBusinessRetry] = useState(0);
  const [shops, setShops] = useState<ShopOption[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [optionsError, setOptionsError] = useState('');
  const cooldown = useRef<{ deadline: number; cancel?: () => void } | undefined>(undefined);
  const [retryBlocked, setRetryBlocked] = useState(false);
  const [optionsRevision, setOptionsRevision] = useState(0);

  const blockReads = useCallback((failure: unknown) => {
    const seconds = failure instanceof ApiError ? (failure.retryAfter ?? 0) : 0;
    if (seconds <= 0) return;
    const deadline = Math.max(cooldown.current?.deadline ?? 0, performance.now() + seconds * 1000);
    cooldown.current?.cancel?.();
    setRetryBlocked(true);
    cooldown.current = {
      deadline,
      cancel: scheduleReadDelay(() => setRetryBlocked(false), deadline - performance.now()),
    };
  }, []);
  useEffect(() => () => cooldown.current?.cancel?.(), []);

  const retry = useCallback(() => {
    if (performance.now() < (cooldown.current?.deadline ?? 0)) return;
    setBusinessRetry(value => value + 1);
  }, []);

  // biome-ignore lint/correctness/useExhaustiveDependencies: optionsRevision 是店铺筛选项的刷新计数，变化时需要重新拉取店铺列表，函数体内不引用它
  useEffect(() => {
    let current = true;
    const controller = new AbortController();
    requestJson<unknown>(bootstrap.rootPath, '/v2/commerce/channel-accounts?limit=500', { signal: controller.signal })
      .then(({ data }) => { if (current) { setShops(decodeShopOptions(data)); setOptionsError(''); } })
      .catch((failure: unknown) => { if (current) setOptionsError(readFailure(failure)); });
    return () => { current = false; controller.abort(); };
  }, [bootstrap.rootPath, optionsRevision]);

  const params = new URLSearchParams();
  const effectiveRange = appliedRange ?? preset.range;
  if (effectiveRange) {
    params.set('start_date', effectiveRange.start);
    params.set('end_date', effectiveRange.end);
  }
  if (shopPk !== null) params.set('shop_pk', String(shopPk));
  const query = params.toString();
  // biome-ignore lint/correctness/useExhaustiveDependencies: refresh 与 roiRetry 是手动刷新和重试计数，变化时需要重新拉取日 ROI，函数体内不引用它们
  useEffect(() => {
    const controller = new AbortController();
    let current = true;
    setRoi(undefined);
    setRoiError('');
    withinRequestLifetime(controller, signal =>
      requestJson<unknown>(bootstrap.rootPath, `/v2/bi/roi-daily?${query}`, { signal }))
      .then(({ data }) => { if (current) setRoi(decodeRoi(data)); })
      .catch((failure: unknown) => {
        if (!current) return;
        setRoiError(readFailure(failure));
        blockReads(failure);
      });
    return () => { current = false; controller.abort(); };
  }, [bootstrap.rootPath, query, refresh, roiRetry, blockReads]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: refresh 与 businessRetry 是手动刷新和重试计数，变化时需要重新拉取经营数据，函数体内不引用它们
  useEffect(() => {
    let current = true;
    const controller = new AbortController();
    setPayload(undefined);
    setLoading(true);
    setError('');
    withinRequestLifetime(controller, signal =>
      requestJson<unknown>(bootstrap.rootPath, `/v2/bi/business?${query}`, { signal }))
      .then(({ data }) => {
        const decoded = decodeBusiness(data);
        if (current) {
          setPayload(decoded);
          setLoading(false);
        }
      })
      .catch((failure: unknown) => {
        if (!current) return;
        setPayload(undefined);
        setLoading(false);
        setError(readFailure(failure));
        blockReads(failure);
      });
    return () => { current = false; controller.abort(); };
  }, [bootstrap.rootPath, query, refresh, businessRetry, blockReads]);

  useEffect(() => {
    if (roi) return;
    const id = roiError
      ? toast.danger('ROI 加载失败', {
          description: roiError, timeout: 0,
          actionProps: {
            children: '重试 ROI', isDisabled: retryBlocked,
            onPress: () => {
              if (performance.now() >= (cooldown.current?.deadline ?? 0)) setRoiRetry(v => v + 1);
            },
          },
        })
      : toast('正在加载 ROI 趋势', { isLoading: true, timeout: 0 });
    return () => { toast.close(id); };
  }, [roi, roiError, retryBlocked]);

  // 提示信息统一走 toast（加载中、加载失败、服务端冷却、输入校验），页面内不再保留内联提示文案；
  // 重试入口放在 toast 的 action 上。空结果、数据占位（—）等内容展示仍内联。
  useEffect(() => {
    if (!loading) return;
    const id = toast('正在加载经营数据', { description: '正在按当前筛选条件计算经营指标，请稍候…', isLoading: true, timeout: 0 });
    return () => { toast.close(id); };
  }, [loading]);
  useEffect(() => {
    if (!error) return;
    let id = '';
    id = toast.danger('经营数据加载失败', { description: error, timeout: 0, actionProps: { children: '重试', onPress: () => { toast.close(id); retry(); } } });
    return () => { toast.close(id); };
  }, [error, retry]);
  useEffect(() => {
    if (!optionsError) return;
    let id = '';
    id = toast.danger('店铺筛选读取失败', { description: optionsError, timeout: 0, actionProps: { children: '重试', onPress: () => { toast.close(id); setOptionsRevision((value) => value + 1); } } });
    return () => { toast.close(id); };
  }, [optionsError]);
  useEffect(() => {
    if (!retryBlocked) return;
    const id = toast.warning('服务端冷却中', { description: '冷却结束后可重试，期间查询操作暂不生效。', timeout: 0 });
    return () => { toast.close(id); };
  }, [retryBlocked]);
  useEffect(() => {
    if (!dateError) return;
    const id = toast.warning(dateError, { description: '输入已保留，修正日期后点击查询。', timeout: 0 });
    return () => { toast.close(id); };
  }, [dateError]);

  // 店铺与自由日期只改草稿，点「查询」才统一提交；预设周期点击后立即按自身日期查询，
  // 保留已生效的店铺筛选且不改动未提交的店铺草稿，重复点击也重新读取。
  // 起止日期必须成对：店铺对比接口只接受完整区间，缺一端按校验失败处理。
  const runQuery = () => {
    if (performance.now() < (cooldown.current?.deadline ?? 0)) return;
    if (draftRange.start && draftRange.end && draftRange.start > draftRange.end) {
      setDateError('开始日期不能晚于结束日期');
      return;
    }
    if (!draftRange.start !== !draftRange.end) {
      setDateError('请选择开始日期和结束日期');
      return;
    }
    setDateError('');
    if (draftPeriod) {
      setPreset(resolvePreset(draftPeriod));
      setAppliedRange(null);
    } else if (!draftRange.start) {
      setPreset(resolvePreset('all'));
      setDraftPeriod('all');
      setAppliedRange(null);
    } else {
      setAppliedRange({ start: draftRange.start, end: draftRange.end });
    }
    setShopPk(draftShopPk);
    setRefresh((value) => value + 1);
  };

  const applyPreset = (next: Period) => {
    if (performance.now() < (cooldown.current?.deadline ?? 0)) return;
    const selected = resolvePreset(next);
    setDraftPeriod(next);
    setDraftRange(selected.range ?? { start: '', end: '' });
    setDateError('');
    setPreset(selected);
    setAppliedRange(null);
    setRefresh((value) => value + 1);
  };

  const empty = payload?.empty;

  return <div className="erp-page grid-cols-[minmax(0,1fr)]">
    <Tabs defaultSelectedKey="business" className="min-w-0">
      <Tabs.ListContainer className="w-fit max-w-full">
        <Tabs.List aria-label="经营视图">
          <Tabs.Tab id="business" className="w-auto whitespace-nowrap">经营概览<Tabs.Indicator /></Tabs.Tab>
          <Tabs.Tab id="outstanding" className="w-auto whitespace-nowrap">未结清利润<Tabs.Indicator /></Tabs.Tab>
        </Tabs.List>
      </Tabs.ListContainer>
      <Tabs.Panel id="business" className="grid min-w-0 gap-6">
        <Card>
          <Card.Content>
            <div className="flex flex-wrap items-end gap-3">
              <ShopPicker shops={shops} shopPk={draftShopPk} onChange={setDraftShopPk} />
              <fieldset className="flex flex-wrap items-end gap-1" aria-label="对比周期">
                {(Object.keys(presets) as Period[]).map((p) => <Button key={p}
                  variant={p === draftPeriod ? 'primary' : 'ghost'}
                  aria-pressed={p === draftPeriod}
                  isDisabled={retryBlocked} onPress={() => applyPreset(p)}>{presets[p]}</Button>)}
              </fieldset>
              <TextField className="min-w-36">
                <Label>开始日期</Label>
                <Input fullWidth className="min-w-0 h-11" type="date" value={draftRange.start} aria-invalid={!!dateError} onClick={openDatePicker} onChange={(event) => { setDraftRange((value) => ({ ...value, start: event.target.value })); setDraftPeriod(null); setDateError(''); }} />
              </TextField>
              <TextField className="min-w-36">
                <Label>结束日期</Label>
                <Input fullWidth className="min-w-0 h-11" type="date" value={draftRange.end} aria-invalid={!!dateError} onClick={openDatePicker} onChange={(event) => { setDraftRange((value) => ({ ...value, end: event.target.value })); setDraftPeriod(null); setDateError(''); }} />
              </TextField>
              <Button isDisabled={retryBlocked} onPress={runQuery}>查询</Button>
            </div>
          </Card.Content>
        </Card>
        {!loading && payload && <ForecastSources value={payload.sources} quality={payload.forecast_quality} />}
        <ComparisonTable data={payload?.comparison} loading={loading} failed={!!error} shopPk={shopPk} />

        <div aria-busy={loading} className="grid min-w-0 grid-cols-[minmax(0,1fr)] gap-6">
          {loading ? <CockpitSkeleton /> : payload && <>
            {empty && <Alert status="default"><Alert.Content><Alert.Title>当前范围暂无经营数据</Alert.Title><Alert.Description>可切换店铺或扩大时间范围；同步任务完成后会自动出现新数据。</Alert.Description></Alert.Content></Alert>}

            <Card>
              <Card.Header>
                <Card.Title render={(props) => <h2 {...props} />} className="text-base font-semibold">利润趋势</Card.Title>
              </Card.Header>
              <Card.Content><CockpitTrend rows={payload.series} /></Card.Content>
            </Card>

          </>}
          <Card>
            <Card.Header>
              <div className="flex items-center justify-between gap-3">
                <Card.Title render={(props) => <h2 {...props} />} className="text-base font-semibold">ROI 趋势</Card.Title>
                <Button size="sm" variant="ghost" isDisabled={retryBlocked || (!roi && !roiError)}
                  onPress={() => setRoiRetry(v => v + 1)}>刷新 ROI</Button>
              </div>
            </Card.Header>
            <Card.Content>{roi ? <CockpitRoiTrend rows={roi.series} /> : <div aria-busy={!roiError} className="min-h-48">—</div>}</Card.Content>
          </Card>
        </div>
      </Tabs.Panel>
      <Tabs.Panel id="outstanding" className="min-w-0">
        <OutstandingProfit rootPath={bootstrap.rootPath} shops={shops} initialShopPk={shopPk} />
      </Tabs.Panel>
    </Tabs>
  </div>;
}

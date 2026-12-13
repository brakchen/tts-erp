import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Button, Card, Chip, Input, Label, Tabs, TextField, toast } from '@heroui/react';
import ShopPicker from './ShopPicker';
import OutstandingProfit from './OutstandingProfit';
import { ApiError, requestJson, scheduleReadDelay } from '../../shared/api/client';
import type { PageProps } from '../../shared/contracts';
import { REPORTING_TIME_LABEL } from '../../shared/reporting-time';
import ShopComparison from './ShopComparison';
import CockpitTrend from './CockpitTrend';
import CockpitRoiTrend from './CockpitRoiTrend';
import { CockpitSkeleton } from './LoadingSkeleton';
import { presets, presetToRange, type Period } from './comparison';
import {
  decodeCockpit,
  decodeFreshnessOverview,
  decodeShopOptions,
  type CockpitPayload,
  type FreshnessOverview,
  type ShopOption,
} from './contracts';
import {
  formatDateRange,
  formatSyncTime,
  timezoneLabel,
  toNumber,
} from './format';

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

export default function BiCockpit({ bootstrap }: PageProps) {
  // 一条筛选栏驱动整页：预设周期与自选区间互斥（appliedRange 非空时覆盖 appliedPeriod），
  // 店铺与日期都只改草稿，点「查询」统一提交；预设按钮即点即生效。
  const [appliedPeriod, setAppliedPeriod] = useState<Period>('week');
  const [appliedRange, setAppliedRange] = useState<{ start: string; end: string } | null>(null);
  // 「全部时间」由服务端确定历史起点和越南昨日，保持自选输入为空。
  const [draftRange, setDraftRange] = useState(() => presetToRange('week') ?? { start: '', end: '' });
  const [dateError, setDateError] = useState('');
  const [shopPk, setShopPk] = useState<number | null>(null);
  const [draftShopPk, setDraftShopPk] = useState<number | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [payload, setPayload] = useState<CockpitPayload>();
  const [shops, setShops] = useState<ShopOption[]>([]);
  const [freshness, setFreshness] = useState<FreshnessOverview>();
  const [freshnessError, setFreshnessError] = useState(false);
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
    setRefresh((value) => value + 1);
  }, []);

  useEffect(() => {
    let current = true;
    const controller = new AbortController();
    requestJson<unknown>(bootstrap.rootPath, '/v2/commerce/channel-accounts?limit=500', { signal: controller.signal })
      .then(({ data }) => { if (current) { setShops(decodeShopOptions(data)); setOptionsError(''); } })
      .catch((failure: unknown) => { if (current) setOptionsError(readFailure(failure)); });
    return () => { current = false; controller.abort(); };
  }, [bootstrap.rootPath, optionsRevision]);

  useEffect(() => {
    let current = true;
    const controller = new AbortController();
    requestJson<unknown>(bootstrap.rootPath, '/v2/sync/freshness-overview', { signal: controller.signal })
      .then(({ data }) => { if (current) { setFreshness(decodeFreshnessOverview(data)); setFreshnessError(false); } })
      .catch(() => { if (current) { setFreshness(undefined); setFreshnessError(true); } });
    return () => { current = false; controller.abort(); };
  }, [bootstrap.rootPath, refresh]);

  useEffect(() => {
    if (performance.now() < (cooldown.current?.deadline ?? 0)) return;
    let current = true;
    const controller = new AbortController();
    const params = new URLSearchParams({ profit_basis: 'shop_comparison' });
    // 所有预设截至越南昨日，自选区间按原样提交。
    const effectiveRange = appliedRange ?? presetToRange(appliedPeriod);
    if (effectiveRange !== null) {
      params.set('start_date', effectiveRange.start);
      params.set('end_date', effectiveRange.end);
    } else {
      params.set('through_yesterday', 'true');
    }
    if (shopPk !== null) params.set('shop_pk', String(shopPk));
    setLoading(true);
    setError('');
    requestJson<unknown>(bootstrap.rootPath, `/v2/bi/cockpit?${params}`, { signal: controller.signal })
      .then(({ data }) => {
        const decoded = decodeCockpit(data);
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
  }, [bootstrap.rootPath, appliedPeriod, appliedRange, shopPk, refresh, blockReads]);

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

  // 店铺与日期都只改草稿，点「查询」才统一提交并发起请求。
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
    if (draftRange.start && draftRange.end) {
      // 草稿与当前预设的换算区间一致时保持预设模式，避免点「查询」反而取消预设高亮。
      const presetRange = appliedRange === null ? presetToRange(appliedPeriod) : null;
      setAppliedRange(presetRange?.start === draftRange.start && presetRange.end === draftRange.end
        ? null
        : { start: draftRange.start, end: draftRange.end });
    } else {
      setAppliedRange(null);
    }
    setShopPk(draftShopPk);
    setRefresh((value) => value + 1);
  };

  // 预设周期与自选区间互斥：点预设即点即生效，并把换算后的区间回填到自选输入。
  const usePreset = (next: Period) => {
    if (performance.now() < (cooldown.current?.deadline ?? 0)) return;
    setAppliedPeriod(next);
    setAppliedRange(null);
    setDraftRange(presetToRange(next) ?? { start: '', end: '' });
    setDateError('');
  };

  const totals = payload?.totals;
  const empty = payload !== undefined && totals !== undefined
    && totals.spu_count === 0 && payload.series.every((point) => point.order_count === 0 && !point.forecast_quality?.total_count && toNumber(point.ad_spend) === 0);

  return <div className="erp-page grid-cols-[minmax(0,1fr)]">
    <Card role="region" aria-label="数据同步进度">
      <Card.Header>
        <Card.Title render={(props) => <h2 {...props} />} className="text-base font-semibold">数据同步进度</Card.Title>
        <Card.Description>{REPORTING_TIME_LABEL}</Card.Description>
      </Card.Header>
      <Card.Content>
        {freshnessError && freshness === undefined
          ? <p className="text-sm text-muted">同步状态加载失败</p>
          : <dl className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5">
            {(freshness?.sources ?? []).map((source) => {
              const severity = severityMeta(source.severity);
              const syncTime = formatSyncTime(source.synced_at);
              return <div key={source.key} data-source={source.key} data-severity={source.severity}>
                <dt className="flex items-center gap-2 font-medium">
                  <Chip size="sm" variant="soft" color={severity.color}><Chip.Label>{severity.text}</Chip.Label></Chip>
                  {source.label}
                </dt>
                <dd className="tabular-nums">
                  <time dateTime={source.synced_at ?? undefined} title={syncTime.title}>{syncTime.label}</time>
                </dd>
                <dd className="text-sm text-muted">{source.detail ?? '—'}</dd>
              </div>;
            })}
            {freshness === undefined && <p className="text-sm text-muted">—</p>}
          </dl>}
      </Card.Content>
    </Card>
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
              <div className="flex flex-wrap items-end gap-1" role="group" aria-label="对比周期">
                {(Object.keys(presets) as Period[]).map((p) => <Button key={p}
                  variant={appliedRange === null && p === appliedPeriod ? 'primary' : 'ghost'}
                  aria-pressed={appliedRange === null && p === appliedPeriod}
                  isDisabled={retryBlocked} onPress={() => usePreset(p)}>{presets[p]}</Button>)}
              </div>
              <TextField className="min-w-36">
                <Label>开始日期</Label>
                <Input fullWidth className="min-w-0 h-11" type="date" value={draftRange.start} aria-invalid={!!dateError} onChange={(event) => { setDraftRange((value) => ({ ...value, start: event.target.value })); setDateError(''); }} />
              </TextField>
              <TextField className="min-w-36">
                <Label>结束日期</Label>
                <Input fullWidth className="min-w-0 h-11" type="date" value={draftRange.end} aria-invalid={!!dateError} onChange={(event) => { setDraftRange((value) => ({ ...value, end: event.target.value })); setDateError(''); }} />
              </TextField>
              <Button isDisabled={retryBlocked} onPress={runQuery}>查询</Button>
              <p className="ml-auto text-sm text-muted">
                {!loading && payload ? `${formatDateRange(payload.range.start, payload.range.end)} · ${timezoneLabel(payload.range.timezone, payload.range.timezone_source)}` : '—'}
              </p>
            </div>
          </Card.Content>
        </Card>
        <ShopComparison rootPath={bootstrap.rootPath} period={appliedPeriod} range={appliedRange} shopPk={shopPk} refresh={refresh} />

        <div aria-busy={loading} className="grid min-w-0 grid-cols-[minmax(0,1fr)] gap-6">
          {loading ? <CockpitSkeleton /> : payload && totals && <>
            {empty && <Alert status="default"><Alert.Content><Alert.Title>当前范围暂无经营数据</Alert.Title><Alert.Description>可切换店铺或扩大时间范围；同步任务完成后会自动出现新数据。</Alert.Description></Alert.Content></Alert>}

            <Card>
              <Card.Header>
                <Card.Title render={(props) => <h2 {...props} />} className="text-base font-semibold">每日趋势</Card.Title>
                <Card.Description>玫红色虚线为预测净利，按订单创建日统计，结算后更新为实际利润。空心菱形表示部分汇总，当日订单均无法估值时断线。悬停可查看覆盖率和补估单量。</Card.Description>
                <Card.Description>{formatDateRange(payload.range.start, payload.range.end)} · {timezoneLabel(payload.range.timezone, payload.range.timezone_source)} · 点击图例可隐藏或显示曲线 · 滚轮或拖动滑块可缩放日期与金额范围</Card.Description>
              </Card.Header>
              <Card.Content><CockpitTrend rows={payload.series} /></Card.Content>
            </Card>

            <Card>
              <Card.Header>
                <Card.Title render={(props) => <h2 {...props} />} className="text-base font-semibold">四个 ROI 每日趋势</Card.Title>
                <Card.Description>{formatDateRange(payload.range.start, payload.range.end)} · {timezoneLabel(payload.range.timezone, payload.range.timezone_source)} · 点击图例可隐藏或显示曲线 · 滚轮或拖动滑块可缩放日期与 ROI 范围</Card.Description>
              </Card.Header>
              <Card.Content><CockpitRoiTrend rows={payload.series} /></Card.Content>
            </Card>
          </>}
        </div>
      </Tabs.Panel>
      <Tabs.Panel id="outstanding" className="min-w-0">
        <OutstandingProfit rootPath={bootstrap.rootPath} shops={shops} initialShopPk={shopPk} />
      </Tabs.Panel>
    </Tabs>
  </div>;
}

function severityMeta(severity: string): { color: 'success' | 'danger'; text: string } {
  return severity === 'ok'
    ? { color: 'success', text: '正常' }
    : { color: 'danger', text: '滞后' };
}

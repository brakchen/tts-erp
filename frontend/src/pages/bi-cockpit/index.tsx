import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Button, Card, Chip, Input, Label, ListBox, Select, TextField, toast } from '@heroui/react';
import { displayShopName } from '../../shared/shop-name';
import { ApiError, requestJson, scheduleReadDelay } from '../../shared/api/client';
import type { PageProps } from '../../shared/contracts';
import ShopComparison from './ShopComparison';
import CockpitTrend from './CockpitTrend';
import CockpitRoiTrend from './CockpitRoiTrend';
import { CockpitSkeleton } from './LoadingSkeleton';
import {
  decodeCockpit,
  decodeFreshnessOverview,
  decodeShopOptions,
  type CockpitPayload,
  type FreshnessOverview,
  type ShopOption,
} from './contracts';
import {
  displayChange,
  formatDateRange,
  formatInteger,
  formatMoney,
  formatRoi,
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
  const [appliedRange, setAppliedRange] = useState<{ start: string; end: string } | null>(null);
  const [draftRange, setDraftRange] = useState({ start: '', end: '' });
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
    if (appliedRange !== null) {
      if (appliedRange.start) params.set('start_date', appliedRange.start);
      if (appliedRange.end) params.set('end_date', appliedRange.end);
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
  }, [bootstrap.rootPath, appliedRange, shopPk, refresh, blockReads]);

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
  const runQuery = () => {
    if (performance.now() < (cooldown.current?.deadline ?? 0)) return;
    if (draftRange.start && draftRange.end && draftRange.start > draftRange.end) {
      setDateError('开始日期不能晚于结束日期');
      return;
    }
    setDateError('');
    setAppliedRange({ start: draftRange.start, end: draftRange.end });
    setShopPk(draftShopPk);
    setRefresh((value) => value + 1);
  };

  const totals = payload?.totals;
  const empty = payload !== undefined && totals !== undefined
    && totals.spu_count === 0 && payload.series.every((point) => point.order_count === 0 && toNumber(point.ad_spend) === 0);

  return <div className="erp-page grid-cols-[minmax(0,1fr)]">
    <ShopComparison rootPath={bootstrap.rootPath} />
    <Card role="region" aria-label="数据同步进度">
      <Card.Header>
        <Card.Title render={(props) => <h2 {...props} />} className="text-base font-semibold">数据同步进度</Card.Title>
        <Card.Description>广告消耗 / 广告状态 / 订单 / 售后 / 汇率最近一次同步 · 全店铺 · 越南时间（UTC+7）</Card.Description>
      </Card.Header>
      <Card.Content>
        {freshnessError && freshness === undefined
          ? <p className="text-sm text-muted">同步状态加载失败</p>
          : <dl className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5">
            {(freshness?.sources ?? []).map((source) => {
              const severity = severityMeta(source.severity);
              return <div key={source.key} data-source={source.key} data-severity={source.severity}>
                <dt className="flex items-center gap-2 font-medium">
                  <Chip size="sm" variant="soft" color={severity.color}><Chip.Label>{severity.text}</Chip.Label></Chip>
                  {source.label}
                </dt>
                <dd className="tabular-nums">
                  <time dateTime={source.synced_at ?? undefined} title={source.synced_at ?? undefined}>{formatSyncTime(source.synced_at)}</time>
                </dd>
                <dd className="text-sm text-muted">{source.detail ?? '—'}</dd>
              </div>;
            })}
            {freshness === undefined && <p className="text-sm text-muted">—</p>}
          </dl>}
      </Card.Content>
    </Card>
    <Card>
      <Card.Content>
        <div className="flex flex-wrap items-end gap-3">
          <Select
            className="min-w-56"
            aria-label="店铺"
            value={`shop:${draftShopPk ?? 'all'}`}
            onChange={(key) => {
              if (typeof key !== 'string') return;
              if (key === 'shop:all') { setDraftShopPk(null); return; }
              const value = Number(key.slice(5));
              if (Number.isSafeInteger(value) && value > 0) setDraftShopPk(value);
            }}
          >
            <Label>店铺</Label>
            <Select.Trigger className="h-11 w-full"><Select.Value /><Select.Indicator /></Select.Trigger>
            <Select.Popover><ListBox>
              <ListBox.Item id="shop:all" textValue="全部店铺">全部店铺</ListBox.Item>
              {draftShopPk !== null && !shops.some((shop) => shop.id === draftShopPk) && <ListBox.Item id={`shop:${draftShopPk}`} textValue={`店铺 ${draftShopPk}`}>{`店铺 ${draftShopPk}`}</ListBox.Item>}
              {shops.map((shop) => {
                const label = `${displayShopName(shop, shop.shop_id)} · ${shop.region ?? '?'}`;
                return <ListBox.Item key={shop.id} id={`shop:${shop.id}`} textValue={label}>{label}</ListBox.Item>;
              })}
            </ListBox></Select.Popover>
          </Select>
          <TextField className="min-w-36">
            <Label>开始日期</Label>
            <Input fullWidth className="min-w-0 h-11" type="date" value={draftRange.start} aria-invalid={!!dateError} onChange={(event) => setDraftRange((value) => ({ ...value, start: event.target.value }))} />
          </TextField>
          <TextField className="min-w-36">
            <Label>结束日期</Label>
            <Input fullWidth className="min-w-0 h-11" type="date" value={draftRange.end} aria-invalid={!!dateError} onChange={(event) => setDraftRange((value) => ({ ...value, end: event.target.value }))} />
          </TextField>
          <Button isDisabled={retryBlocked} onPress={runQuery}>查询</Button>
          <p className="ml-auto text-sm text-muted">
            {!loading && payload ? `${formatDateRange(payload.range.start, payload.range.end)} · ${timezoneLabel(payload.range.timezone, payload.range.timezone_source)}` : '—'}
          </p>
        </div>
      </Card.Content>
    </Card>

    <div aria-busy={loading} className="grid min-w-0 gap-6">
      {loading ? <CockpitSkeleton /> : payload && totals && <>
        {empty && <Alert status="default"><Alert.Content><Alert.Title>当前范围暂无经营数据</Alert.Title><Alert.Description>可切换店铺或扩大时间范围；同步任务完成后会自动出现新数据。</Alert.Description></Alert.Content></Alert>}
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          <MetricCard label="GMV" value={formatMoney(totals.gmv)} hint="已付款订单行金额，CNY" change={displayChange(totals.gmv, payload.previous?.gmv ?? null)} />
          <MetricCard label="净收入" value={formatMoney(totals.net_revenue)} hint="结算净额 + 未结算净额估算" />
          <MetricCard label="净利" value={formatMoney(totals.net_profit)} hint="净收入 − 采购成本 − 取消全损货本 − 广告消耗" tone={(toNumber(totals.net_profit) ?? 0) < 0 ? 'danger' : undefined} />
          <MetricCard label="广告花费" value={formatMoney(totals.ad_spend)} hint="产品维度广告消耗，CNY" change={displayChange(totals.ad_spend, payload.previous?.ad_spend ?? null)} />
          <MetricCard label="真实 ROI" value={formatRoi(totals.roi_real)} hint="已结算口径；无样本显示 —" />
          <MetricCard label="订单数" value={formatInteger(totals.order_count)} hint="已付款订单（去重）" change={displayChange(String(totals.order_count), payload.previous ? String(payload.previous.order_count) : null)} />
        </div>

        <Card>
          <Card.Header>
            <Card.Title render={(props) => <h2 {...props} />} className="text-base font-semibold">每日趋势</Card.Title>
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
  </div>;
}

function severityMeta(severity: string): { color: 'success' | 'warning' | 'danger' | 'default'; text: string } {
  switch (severity) {
    case 'ok': return { color: 'success', text: '正常' };
    case 'warn': return { color: 'warning', text: '滞后' };
    case 'crit': return { color: 'danger', text: '严重滞后' };
    default: return { color: 'default', text: '未知' };
  }
}

function MetricCard({ label, value, hint, change, tone }: {
  label: string;
  value: string;
  hint: string;
  tone?: 'danger';
  change?: { text: string; direction: 'up' | 'down' | 'flat' } | null;
}) {
  return <Card variant="secondary" role="region" aria-label={label}>
    <Card.Header><Card.Title className="text-muted">{label}</Card.Title></Card.Header>
    <Card.Content>
      <p className={`text-3xl font-semibold tabular-nums${tone === 'danger' ? ' text-danger' : ''}`}>{value}</p>
      <div className="mt-1 flex flex-wrap items-center gap-2">
        <Card.Description>{hint}</Card.Description>
        {change && <Chip size="sm" variant="soft" color={change.direction === 'up' ? 'success' : change.direction === 'down' ? 'danger' : 'default'}>
          <Chip.Label>{`${change.direction === 'up' ? '↑' : change.direction === 'down' ? '↓' : '→'} ${change.text}（展示值）`}</Chip.Label>
        </Chip>}
      </div>
    </Card.Content>
  </Card>;
}

import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Button, Card, Chip, Input, Label, ListBox, Link, Select, Table, TextField, toast } from '@heroui/react';
import PageIntro from '../../shared/PageIntro';
import { displayShopName } from '../../shared/shop-name';
import { ApiError, requestJson, scheduleReadDelay } from '../../shared/api/client';
import { pathFor } from '../../shared/api/paths';
import type { PageProps } from '../../shared/contracts';
import CockpitTrend from './CockpitTrend';
import CockpitRoiTrend from './CockpitRoiTrend';
import ShopComparison from './ShopComparison';
import {
  decodeCockpit,
  decodeCoverage,
  decodeShopOptions,
  decodeSyncStatus,
  type CockpitPayload,
  type ShopOption,
} from './contracts';
import {
  displayChange,
  formatDateRange,
  formatInteger,
  formatMoney,
  formatPercent,
  formatRoi,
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
  const [coverage, setCoverage] = useState<{ total_spus: number | null; missing_cost_spus: number | null }>();
  const [lateJobs, setLateJobs] = useState<number>();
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
    Promise.all([
      requestJson<unknown>(bootstrap.rootPath, '/v2/reporting/coverage', { signal: controller.signal }),
      requestJson<unknown>(bootstrap.rootPath, '/v2/sync/status', { signal: controller.signal }),
    ]).then(([coverageResponse, syncResponse]) => {
      if (!current) return;
      setCoverage(decodeCoverage(coverageResponse.data));
      setLateJobs(decodeSyncStatus(syncResponse.data).jobs.filter((job) => job.severity === 'crit' || job.severity === 'warn').length);
    }).catch(() => { if (current) { setCoverage(undefined); setLateJobs(undefined); } });
    return () => { current = false; controller.abort(); };
  }, [bootstrap.rootPath, refresh]);

  useEffect(() => {
    if (performance.now() < (cooldown.current?.deadline ?? 0)) return;
    let current = true;
    const controller = new AbortController();
    const params = new URLSearchParams();
    if (appliedRange !== null) {
      if (appliedRange.start) params.set('start_date', appliedRange.start);
      if (appliedRange.end) params.set('end_date', appliedRange.end);
    }
    if (shopPk !== null) params.set('shop_pk', String(shopPk));
    const query = params.toString();
    setLoading(true);
    setError('');
    requestJson<unknown>(bootstrap.rootPath, query ? `/v2/bi/cockpit?${query}` : '/v2/bi/cockpit', { signal: controller.signal })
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

  const spuWindowQuery = `&w_start=${appliedRange?.start ?? ''}&w_end=${appliedRange?.end ?? ''}`;
  const totals = payload?.totals;
  const empty = payload !== undefined && totals !== undefined
    && totals.spu_count === 0 && payload.series.every((point) => point.order_count === 0 && toNumber(point.ad_spend) === 0);
  const showShopComparison = shopPk === null && (payload?.shops.length ?? 0) > 1;

  return <div className="erp-page space-y-4">
    <PageIntro
      eyebrow="BUSINESS COCKPIT"
      title="经营驾驶舱"
      description="全局 GMV、净利、广告与店铺对比；金额与口径由服务端计算，切换店铺可看单店利润。"
    />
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
            {payload ? `${formatDateRange(payload.range.start, payload.range.end)} · ${timezoneLabel(payload.range.timezone, payload.range.timezone_source)}` : '—'}
          </p>
        </div>
      </Card.Content>
    </Card>

    {payload && totals && <>
      {empty && <Alert status="default"><Alert.Content><Alert.Title>当前范围暂无经营数据</Alert.Title><Alert.Description>可切换店铺或扩大时间范围；同步任务完成后会自动出现新数据。</Alert.Description></Alert.Content></Alert>}
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
        <MetricCard label="GMV" value={formatMoney(totals.gmv)} hint="已付款订单行金额，CNY" change={displayChange(totals.gmv, payload.previous?.gmv ?? null)} />
        <MetricCard label="净收入" value={formatMoney(totals.net_revenue)} hint="结算净额 + 未结算净额估算" />
        <MetricCard label="净利" value={formatMoney(totals.net_profit)} hint="净收入 − 货本 − 广告消耗" tone={(toNumber(totals.net_profit) ?? 0) < 0 ? 'danger' : undefined} />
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

      <div className={`grid gap-4${showShopComparison ? ' xl:grid-cols-2' : ''}`}>
        {showShopComparison && <Card>
          <Card.Header>
            <Card.Title render={(props) => <h2 {...props} />} className="text-base font-semibold">店铺对比</Card.Title>
            <Card.Description>{`全部店铺（${payload.scope.shop_count}）· 点击选择店铺，点查询后生效`}</Card.Description>
          </Card.Header>
          <Card.Content>
            <ShopComparison shops={payload.shops} onSelect={setDraftShopPk} />
          </Card.Content>
        </Card>}

        <Card>
          <Card.Header>
            <Card.Title render={(props) => <h2 {...props} />} className="text-base font-semibold">净利前 10 SPU</Card.Title>
            <Card.Description>{currencyLabel(payload.currency.display)} · 点击进入 SPU ROI 详情</Card.Description>
          </Card.Header>
          <Card.Content>
            {payload.top_spus.length === 0
              ? <p>当前范围暂无 SPU 利润数据</p>
              : <Table variant="secondary" className="erp-table erp-compact-table">
                <Table.ScrollContainer className="erp-table-scroll" role="region" aria-label="净利前 10 SPU 横向滚动区域" tabIndex={0}>
                  <Table.Content aria-label="净利前 10 SPU" className="min-w-[36rem] erp-table-content">
                    <Table.Header className="erp-table-head">
                      <Table.Column className="erp-table-column" isRowHeader>SPU</Table.Column>
                      <Table.Column className="erp-table-column">店铺</Table.Column>
                      <Table.Column className="erp-table-column">净利</Table.Column>
                      <Table.Column className="erp-table-column">GMV</Table.Column>
                      <Table.Column className="erp-table-column">ROI</Table.Column>
                      <Table.Column className="erp-table-column">订单</Table.Column>
                    </Table.Header>
                    <Table.Body className="erp-table-body">
                      {payload.top_spus.map((spu) => <Table.Row className="erp-table-row" key={spu.spu_pk} id={spu.spu_pk}>
                        <Table.Cell className="erp-table-cell">
                          {spu.shop_pk !== null && spu.spu_id
                            ? <Link href={pathFor(bootstrap.rootPath, `/v2/pages/spu-roi?shop_pk=${spu.shop_pk}&spu_ids=${encodeURIComponent(spu.spu_id)}${spuWindowQuery}`)}>
                              <span className="block max-w-64 break-words">{spu.title ?? spu.spu_id}</span>
                            </Link>
                            : <span className="block max-w-64 break-words">{spu.title ?? spu.spu_id ?? '—'}</span>}
                        </Table.Cell>
                        <Table.Cell className="erp-table-cell">{spu.shop_name ?? spu.shop_id ?? '—'}</Table.Cell>
                        <Table.Cell className="erp-table-cell tabular-nums">{formatMoney(spu.net_profit)}</Table.Cell>
                        <Table.Cell className="erp-table-cell tabular-nums">{formatMoney(spu.gmv)}</Table.Cell>
                        <Table.Cell className="erp-table-cell tabular-nums">{formatRoi(spu.roi_real)}</Table.Cell>
                        <Table.Cell className="erp-table-cell tabular-nums">{formatInteger(spu.order_count)}</Table.Cell>
                      </Table.Row>)}
                    </Table.Body>
                  </Table.Content>
                </Table.ScrollContainer>
              </Table>}
          </Card.Content>
        </Card>
      </div>

      <Card>
        <Card.Header><Card.Title render={(props) => <h2 {...props} />} className="text-base font-semibold">数据质量</Card.Title></Card.Header>
        <Card.Content>
          <dl className="grid gap-4 sm:grid-cols-3">
            <div>
              <dt className="font-medium">退款率</dt>
              <dd className="tabular-nums">{formatPercent(totals.refund_rate)}</dd>
              <dd className="text-sm text-muted">窗口内已付款订单退款口径</dd>
            </div>
            <div>
              <dt className="font-medium">缺成本 SPU</dt>
              <dd className="tabular-nums">{coverage ? `${formatInteger(coverage.missing_cost_spus)} / ${formatInteger(coverage.total_spus)}` : '—'}</dd>
              <dd className="text-sm text-muted">未录入采购价，净利使用默认成本估算</dd>
            </div>
            <div>
              <dt className="font-medium">同步落后作业</dt>
              <dd className="tabular-nums">{lateJobs === undefined ? '—' : formatInteger(lateJobs)}</dd>
              <dd className="text-sm text-muted">落后 1 个周期及以上（红/黄）</dd>
            </div>
          </dl>
        </Card.Content>
      </Card>
    </>}
  </div>;
}

function currencyLabel(display: string): string {
  return display === 'CNY' ? '金额单位 CNY' : `金额单位 ${display}`;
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

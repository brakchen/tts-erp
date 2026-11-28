import { useState, type ReactNode } from 'react';
import { Button, Card, Disclosure, Modal, Table } from '@heroui/react';
import { optionalRecord, text, type Overview, type RecordValue } from './contracts';
import { displayDecimal } from '../ad-daily/query';
import { reportingDate } from './query';

const decimalDisplay = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const percentDisplay = new Intl.NumberFormat('zh-CN', { style: 'percent', minimumFractionDigits: 2, maximumFractionDigits: 2 });
const priceDisplay = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
function displayInput(value: unknown): string | undefined { return ['string', 'number'].includes(typeof value) && /^-?\d+(\.\d+)?$/.test(String(value)) ? String(value) : undefined; }
/** Display-only rounding. Intl consumes exact decimal strings and defaults to halfExpand.
 * https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/Intl/NumberFormat/format
 * ES2022 typings omit the native decimal-string overload; do not convert it to Number. */
function roundedDisplay(formatter: Intl.NumberFormat, value: string): string { const format = formatter.format as (value: string | number | bigint) => string; return format(value).replace(/^-0\.00(?=%?$)/, '0.00'); }
export function displayValue(value: unknown): string { const raw = displayInput(value); if (raw === undefined) return '—'; return raw.includes('.') ? roundedDisplay(decimalDisplay, raw) : displayDecimal(raw); }
export function displayPercent(value: unknown): string { const raw = displayInput(value); return raw === undefined ? '—' : roundedDisplay(percentDisplay, raw); }
export function priceValue(value: unknown, estimated: boolean): string { const raw = displayInput(value); return raw === undefined ? '—' : `${estimated ? '≈' : ''}${roundedDisplay(priceDisplay, raw)}`; }
function numericPolarity(value: unknown): 'positive' | 'negative' | 'neutral' {
  const raw = displayInput(value);
  if (raw === undefined || /^-?0+(?:\.0+)?$/.test(raw)) return 'neutral';
  return raw.startsWith('-') ? 'negative' : 'positive';
}
function currentProfitClass(status: unknown): string | undefined {
  if (status === 'loss') return 'text-danger';
  if (status === 'profit') return 'text-accent';
}
function projectedProfitClass(value: unknown): string | undefined {
  const polarity = numericPolarity(value);
  if (polarity === 'negative') return 'text-danger';
  if (polarity === 'positive') return 'text-accent';
}
function revenueClass(value: unknown): string | undefined {
  return numericPolarity(value) === 'negative' ? 'text-danger' : undefined;
}
/** Compare two server decimal strings without Number(). Missing or invalid values are not comparable. */
export function compareDecimals(left: unknown, right: unknown): number | undefined {
  const leftRaw = displayInput(left);
  const rightRaw = displayInput(right);
  if (leftRaw === undefined || rightRaw === undefined) return undefined;
  const normalize = (raw: string) => {
    const negative = raw.startsWith('-');
    const unsigned = negative ? raw.slice(1) : raw;
    const [integerRaw, fraction = ''] = unsigned.split('.');
    const integer = integerRaw.replace(/^0+/, '') || '0';
    const zero = integer === '0' && /^0*$/.test(fraction);
    return { negative: negative && !zero, integer, fraction };
  };
  const a = normalize(leftRaw);
  const b = normalize(rightRaw);
  if (a.negative !== b.negative) return a.negative ? -1 : 1;
  const sign = a.negative ? -1 : 1;
  if (a.integer.length !== b.integer.length) return sign * (a.integer.length > b.integer.length ? 1 : -1);
  if (a.integer !== b.integer) return sign * (a.integer > b.integer ? 1 : -1);
  const width = Math.max(a.fraction.length, b.fraction.length);
  const leftFraction = a.fraction.padEnd(width, '0');
  const rightFraction = b.fraction.padEnd(width, '0');
  if (leftFraction === rightFraction) return 0;
  return sign * (leftFraction > rightFraction ? 1 : -1);
}
function roiActualClass(actual: unknown, breakeven: unknown): string | undefined {
  const compared = compareDecimals(actual, breakeven);
  if (compared === undefined) return undefined;
  return compared >= 0 ? 'text-accent' : 'text-danger';
}
function roiEstimatePrefix(field: string, values: RecordValue): string {
  return field === 'ad_system_breakeven_roi' && values.ad_system_breakeven_roi_status === 'estimated_known_costs' && displayInput(values[field]) !== undefined ? '≈' : '';
}
export const currentMetrics: [string, string, string, boolean?][] = [
  ['总单量', 'total_orders', 'sum-total-orders'], ['广告消耗', 'spend', 'sum-spend'], ['有效单量', 'effective_order_count', 'sum-orders'], ['有效销售', 'effective_sales', 'sum-sales'],
  ['退款数', 'refund_order_count', 'sum-refund-count'], ['退款率', 'refund_rate', 'sum-refund-rate', true], ['严格全损单', 'strict_full_loss_order_count', 'sum-loss-qty'], ['严格全损率', 'strict_full_loss_rate', 'sum-loss-rate', true],
  ['国内取消量', 'domestic_cancelled_order_count', 'sum-cancel-count'], ['国内取消率', 'cancel_rate', 'sum-cancel-rate', true], ['净利润', 'net_profit', 'sum-net-profit'], ['实际ROI', 'roi_real', 'sum-roi'],
  ['实际保本ROI', 'roi_breakeven', 'sum-roi-breakeven'], ['广告系统实际ROI', 'ad_system_actual_roi', 'sum-roi-ad-actual'], ['广告系统保本ROI', 'ad_system_breakeven_roi', 'sum-roi-ad'],
];
const projectedMetrics: [string, string, string, boolean?][] = [
  ['已完结样本单', 'projection_completed_basis_order_count', 'sum-projection-completed-basis-orders'], ['已完结全损单', 'projection_completed_full_loss_order_count', 'sum-projection-completed-loss-orders'], ['已完结订单全损率', 'completed_full_loss_rate', 'sum-projection-full-loss-rate', true],
  ['未结算订单', 'unsettled_order_count', 'sum-unresolved-orders'], ['未结算已送达订单', 'delivered_unsettled_order_count', 'sum-delivered-unsettled-orders'], ['待完结风险订单', 'full_loss_exposure_unsettled_order_count', 'sum-full-loss-exposure-unsettled-orders'], ['预计未来新增全损件', 'projected_future_full_loss_qty', 'sum-projected-future-loss-qty'],
  ['预计净收入', 'projected_net_revenue', 'sum-projected-net-revenue'], ['预计净利润', 'projected_net_profit', 'sum-projected-net-profit'], ['预计ROI', 'projected_roi_real', 'sum-projected-roi'], ['预计保本ROI', 'projected_roi_breakeven', 'sum-projected-breakeven-roi'], ['预计广告系统ROI', 'projected_ad_system_actual_roi', 'sum-projected-ad-roi'], ['预计广告系统保本ROI', 'projected_ad_system_breakeven_roi', 'sum-projected-ad-breakeven-roi'],
];
/** Read-only explanations carried over from the approved metric contract; no
 * formula is executed here. Server presentation hints take precedence. */
export const metricHints: Record<string, string> = {
  gmv: '服务端当前经营范围的 GMV，未扣退款。', cogs_total: '按各 SPU 当前采购单价计算，包含全部已确认全损货本，每件只计一次；汇总跟随经营范围，不受分页影响。', net_revenue: '服务端当前净收入汇总；未提供时显示 —，不由其他指标反推。', strict_full_loss_cost: '全部已确认全损货本，包含符合条件的海外取消全损；已包含在采购成本中，不再额外扣除。',
  total_orders: '所选店铺、SPU 范围与经营窗口内按订单去重的总单量。汇总不能由当前页 SPU 行相加。', spend: '当前经营窗口的广告消耗，服务端按同一汇率快照换算为 CNY。', effective_order_count: '有效销售订单数减去其中退款订单数，由服务端去重。', effective_sales: '有效销售订单 GMV 减去退款金额，统一 CNY。',
  refund_order_count: '已完结退款关联的有效订单数，按订单去重。', refund_rate: '退款订单数占当前范围全部订单的比例；无有效分母显示 —。', strict_full_loss_order_count: '当前经营范围内符合终局物流全损，或海外暴露且最终全额退款的订单数。', strict_full_loss_rate: '严格全损订单数占当前范围全部订单的比例。',
  domestic_cancelled_order_count: '国内取消订单数，排除已归入海外全损的取消订单。', cancel_rate: '国内取消订单数占全部订单的比例，海外取消不重复进入分子。', net_profit: '当前净收入减去货本与广告消耗；已结算使用实际到账，未结算估算由服务端标记。', roi_real: '实际 ROI 使用服务端净收入、全损成本与广告消耗计算，无广告消耗显示 —。', roi_breakeven: '服务端计算的净利润为零时 ROI 临界值；无可解分母时显示 —。',
  ad_system_actual_roi: '广告系统实际ROI = 广告归因GMV ÷ 广告实际消耗；无广告消耗显示 —。', ad_system_breakeven_roi: '广告系统保本ROI = 广告归因GMV ÷ 最大可承受广告费。≈ 表示已知成本下限估算，结算外必要成本尚未完整纳入；无解显示 —。',
  projection_status: '预测可用性由服务端决定，不因切换样本天数自动视为可用。', projection_completed_basis_order_count: '独立成熟样本窗口内的已完结订单数，与当前经营日期窗口分开。', projection_completed_full_loss_order_count: '独立成熟样本中已确认严格全损的订单数。', completed_full_loss_rate: '成熟样本的严格全损订单数占已完结样本订单数的比例。', unsettled_order_count: '当前经营范围内尚未结算的订单数。', delivered_unsettled_order_count: '未结算但已送达或已完成的订单，不再预测未来拒收或配送失败。', full_loss_exposure_unsettled_order_count: '当前经营范围内尚未送达、尚未确认终局全损的未结算风险订单。', projected_future_full_loss_qty: '服务端按成熟样本风险率预测未来新增全损件数，不重复计入已经确认的损失。',
  projected_net_revenue: '服务端提供的预计最终净收入，已结算实际、已送达未结算估算与待完结风险池分开处理。', projected_net_profit: '当前经营范围的预计最终净利润；货本与广告不重复扣除。', projected_roi_real: '预计最终 ROI，仅在大盘展示，不作为单个 SPU 的预测。', projected_roi_breakeven: '服务端按预计净收入与保留货本给出的保本 ROI；样本不足或无解显示 —。', projected_ad_system_actual_roi: '预计广告系统 ROI 使用服务端归因 GMV 与广告消耗；不由浏览器调整归因金额。', projected_ad_system_breakeven_roi: '服务端给出的预计广告系统保本 ROI；分母不可用时显示 —。',
};
export function Metrics({ values, metrics = currentMetrics, prefix = '', meta = {}, labels = {}, missingNotes = {}, showHints = true }: { values: RecordValue; metrics?: typeof currentMetrics; prefix?: string; meta?: RecordValue; labels?: Record<string, string>; missingNotes?: Record<string, string>; showHints?: boolean }) {
  const [hint, setHint] = useState<{ label: string; body: string }>(); const presentation = optionalRecord(meta.presentation); const hints = optionalRecord(presentation.summary_hints); const pnl = optionalRecord(presentation.pnl_hints);
  return <><dl className="erp-profit-metrics">{metrics.map(([originalLabel, field, id, percent]) => { const label = labels[field] ?? originalLabel; const missing = values[field] == null || values[field] === ''; return <div key={field}><dt className="flex items-center gap-1">{label}{showHints && <Button size="sm" variant="ghost" className="erp-metric-hint" aria-label={`查看${label}口径`} onPress={() => setHint({ label, body: text(hints[field] ?? (field === 'net_profit' ? pnl.net_profit : field === 'spend' ? pnl.ad_spend : field === 'cogs_total' ? pnl.cogs : undefined) ?? metricHints[field]) })}>?</Button>}</dt><dd id={prefix + id} className={(field === 'net_profit' && values.profit_status === 'loss') || (field === 'projected_net_profit' && String(values[field]).startsWith('-')) ? 'text-danger' : field === 'net_profit' && values.profit_status === 'profit' ? 'text-accent' : undefined}>{field === 'ad_system_breakeven_roi' && values.ad_system_breakeven_roi_status === 'estimated_known_costs' && values[field] != null ? '≈' : ''}{percent ? displayPercent(values[field]) : displayValue(values[field])}</dd>{missing && missingNotes[field] && <small className="erp-overview-missing">{missingNotes[field]}</small>}</div>; })}</dl>
    <Modal.Backdrop isOpen={Boolean(hint)} onOpenChange={(open) => { if (!open) setHint(undefined); }}><Modal.Container><Modal.Dialog><Modal.CloseTrigger aria-label="关闭指标说明" /><Modal.Header><Modal.Heading>{hint?.label}口径</Modal.Heading></Modal.Header><Modal.Body><p>{hint?.body}</p></Modal.Body></Modal.Dialog></Modal.Container></Modal.Backdrop></>;
}
const overviewLabels = { projected_future_full_loss_qty: '预计新增全损（件）', unsettled_order_count: '未结算', delivered_unsettled_order_count: '已送达未结算', full_loss_exposure_unsettled_order_count: '待完结风险' };
const currentRoiMetrics = currentMetrics.filter((item) => item[1].includes('roi'));
const projectedRoiMetrics = projectedMetrics.filter((item) => item[1].includes('roi'));
const profitExposureFields = ['unsettled_order_count', 'delivered_unsettled_order_count', 'full_loss_exposure_unsettled_order_count'];
/** Headline band above the cards: the six numbers a reader scans first. Detail
 * stays in the cards below; both read the same server-computed totals. */
const kpiMetrics: [string, string, string, boolean?][] = [
  ['净利润', 'net_profit', 'net-profit'], ['预计净利润', 'projected_net_profit', 'projected-net-profit'],
  ['实际ROI', 'roi_real', 'roi-real'], ['广告消耗', 'spend', 'spend'],
  ['有效GMV', 'effective_sales', 'effective-sales'], ['退款率', 'refund_rate', 'refund-rate', true],
];

const roiPairs = [0, 2].map((offset) => ({
  actual: currentRoiMetrics[offset],
  breakeven: currentRoiMetrics[offset + 1],
  projectedActual: projectedRoiMetrics[offset],
  projectedBreakeven: projectedRoiMetrics[offset + 1],
}));
function ProfitHeadline({ data, showMissingNote }: { data: Overview; showMissingNote: boolean }) {
  const totals = data.totals;
  const missingRevenue = showMissingNote && (totals.net_revenue == null || totals.net_revenue === '');
  return <div className="erp-overview-comparison">
    <div>
      <h4>当前</h4>
      <div className="erp-overview-primary"><dl className="erp-profit-metrics">
        <div><dt>净利润</dt><dd id="sum-net-profit" className={currentProfitClass(totals.profit_status)}>{displayValue(totals.net_profit)}</dd></div>
        <div><dt>净收入</dt><dd id="sum-net-revenue" className={revenueClass(totals.net_revenue)}>{displayValue(totals.net_revenue)}</dd>{missingRevenue && <small className="erp-overview-missing">未提供汇总；净利润为服务端结果</small>}</div>
      </dl></div>
    </div>
    <div>
      <h4>预计最终</h4>
      <div className="erp-overview-primary"><dl className="erp-profit-metrics">
        <div><dt>预计净利润</dt><dd id="sum-projected-net-profit" className={projectedProfitClass(totals.projected_net_profit)}>{displayValue(totals.projected_net_profit)}</dd></div>
        <div><dt>预计净收入</dt><dd id="sum-projected-net-revenue" className={revenueClass(totals.projected_net_revenue)}>{displayValue(totals.projected_net_revenue)}</dd></div>
      </dl></div>
    </div>
  </div>;
}

function RoiSide({ current, projected, values, currentClass, projectedClass }: { current: (typeof currentMetrics)[number]; projected: (typeof currentMetrics)[number]; values: RecordValue; currentClass?: string; projectedClass?: string }) {
  const [currentLabel, currentField, currentId] = current;
  const [projectedLabel, projectedField, projectedId] = projected;
  return <div id={currentField}>
    <div className="erp-overview-primary"><dl className="erp-profit-metrics">
      <div><dt>{currentLabel}</dt><dd id={currentId} className={currentClass}>{roiEstimatePrefix(currentField, values)}{displayValue(values[currentField])}</dd></div>
    </dl></div>
    <dl className="erp-overview-roi-projected">
      <div><dt>{projectedLabel}</dt><dd id={projectedId} className={projectedClass}>{displayValue(values[projectedField])}</dd></div>
    </dl>
  </div>;
}

function ProfitComparison({ data }: { data: Overview }) {
  const totals = data.totals;
  return <div className="erp-overview-roi" role="group" aria-label="ROI对照">
    {roiPairs.map(({ actual, breakeven, projectedActual, projectedBreakeven }) => <section key={actual[1]} className="erp-overview-roi-pair" aria-label={`${actual[0]}与${breakeven[0]}对照`}>
      <RoiSide current={actual} projected={projectedActual} values={totals} currentClass={roiActualClass(totals[actual[1]], totals[breakeven[1]])} projectedClass={roiActualClass(totals[projectedActual[1]], totals[projectedBreakeven[1]])} />
      <RoiSide current={breakeven} projected={projectedBreakeven} values={totals} />
    </section>)}
  </div>;
}

function ProfitHelp({ data }: { data: Overview }) {
  const presentation = optionalRecord(data.meta.presentation);
  const hints = optionalRecord(presentation.summary_hints);
  const pnl = optionalRecord(presentation.pnl_hints);
  const items = [
    ['当前净利润', 'net_profit'], ['当前净收入', 'net_revenue'],
    ['预计净利润', 'projected_net_profit'], ['预计净收入', 'projected_net_revenue'],
    ...currentRoiMetrics.map(([label, field]) => [label, field]),
    ...projectedRoiMetrics.map(([label, field]) => [label, field]),
    ...projectedMetrics.filter(([, field]) => profitExposureFields.includes(field) || field === 'projected_future_full_loss_qty')
      .map(([label, field]) => [overviewLabels[field as keyof typeof overviewLabels] ?? label, field]),
  ];
  return <Modal.Root>
    <Button size="sm" variant="ghost" className="erp-metric-hint" aria-label="查看利润与 ROI 口径">?</Button>
    <Modal.Backdrop><Modal.Container size="lg" scroll="inside"><Modal.Dialog>
      <Modal.CloseTrigger aria-label="关闭利润与 ROI 口径" />
      <Modal.Header><Modal.Heading>利润与 ROI 口径</Modal.Heading></Modal.Header>
      <Modal.Body><dl className="grid gap-3">{items.map(([label, field]) => <div key={field}>
        <dt className="font-semibold">{label}</dt>
        <dd>{text(hints[field] ?? (field === 'net_profit' ? pnl.net_profit : undefined) ?? metricHints[field])}</dd>
      </div>)}</dl></Modal.Body>
    </Modal.Dialog></Modal.Container></Modal.Backdrop>
  </Modal.Root>;
}

export function Summary({ data, scope, stateMessage, salesPrices, costPrices, feeFacts, projectionControl, reportingRegion }: { data: Overview; scope?: string; stateMessage?: string; salesPrices?: ReactNode; costPrices?: ReactNode; feeFacts?: ReactNode; projectionControl?: ReactNode; reportingRegion?: string | null }) {
  const presentation = optionalRecord(data.meta.presentation);
  const costEstimated = Array.isArray(data.meta.warnings) && data.meta.warnings.includes('default_unit_cost_used');
  const projection = optionalRecord(data.meta.projection); const status: Record<string, string> = { available: '可预测', no_unsettled_orders: '无未结算订单', insufficient_sample: '样本不足' };
  const profitStatus: Record<string, string> = { profit: '盈利', loss: '亏损', break_even: '持平', unavailable: '不可用' };
  const calculatedAt = typeof projection.calculated_at === 'string' ? new Date(projection.calculated_at) : undefined;
  const calculatedDay = calculatedAt && Number.isFinite(calculatedAt.getTime()) ? reportingDate(calculatedAt, reportingRegion) : null;
  return <section id="summaries" className="erp-overview space-y-4" aria-label="经营概览" aria-live="polite">
    <header className="erp-overview-heading"><div><p className="erp-time-label">跟随经营日期</p><h2 className="erp-section-heading">经营概览</h2></div><span className="erp-report-range">{scope ?? '—'} · CNY</span></header>
    {stateMessage && <p role="status" className="erp-table-meta">{stateMessage}</p>}
    <div className="erp-overview-kpis"><Metrics values={data.totals} meta={data.meta} metrics={kpiMetrics} prefix="kpi-" /></div>
    <div className="erp-overview-grid">
      <Card aria-label="销售"><Card.Header><Card.Title>销售</Card.Title></Card.Header><Card.Content>
        <div className="erp-overview-primary"><Metrics values={data.totals} meta={data.meta} labels={overviewLabels} metrics={[[ 'GMV', 'gmv', 'sum-gmv' ]]} /></div>
        <Metrics values={data.totals} meta={data.meta} metrics={currentMetrics.filter((item) => ['total_orders', 'effective_order_count', 'refund_order_count', 'refund_rate', 'domestic_cancelled_order_count', 'cancel_rate'].includes(item[1]))} />
        {salesPrices}
      </Card.Content></Card>
      <Card aria-label="成本"><Card.Header><Card.Title>成本</Card.Title></Card.Header><Card.Content>
        <div className="erp-overview-primary"><Metrics values={data.totals} meta={data.meta} labels={overviewLabels} missingNotes={stateMessage ? undefined : { cogs_total: '未提供汇总；采购价为单件口径' }} metrics={[[ '采购成本', 'cogs_total', 'sum-purchase-cost' ]]} /></div>
        {!stateMessage && costEstimated && <p className="erp-table-meta">采购成本含估算：{text(presentation.default_cost_alert_message)}</p>}
        <Metrics values={data.totals} meta={data.meta} metrics={[[ '其中：全损成本', 'strict_full_loss_cost', 'sum-full-loss-cost' ], ...currentMetrics.filter((item) => ['strict_full_loss_order_count', 'strict_full_loss_rate'].includes(item[1]))]} />
        {feeFacts}{costPrices}
      </Card.Content></Card>
      <Card className="erp-overview-profit" aria-label="利润"><Card.Header className="flex-row flex-wrap items-center justify-between gap-3"><Card.Title>利润</Card.Title><div className="flex flex-wrap items-center gap-3"><span className={data.totals.profit_status === 'loss' ? 'text-danger' : data.totals.profit_status === 'profit' ? 'text-accent' : 'erp-table-meta'}>{profitStatus[String(data.totals.profit_status)] ?? text(data.totals.profit_status)}</span><span id="sum-projection-status" className="erp-table-meta">{status[String(data.totals.projection_status)] ?? text(data.totals.projection_status)}</span>{projectionControl}<ProfitHelp data={data} /></div></Card.Header><Card.Content className="space-y-4">
        <ProfitHeadline data={data} showMissingNote={!stateMessage} /><ProfitComparison data={data} />
        <div className="erp-profit-exposure"><Metrics values={data.totals} meta={data.meta} labels={overviewLabels} showHints={false} metrics={projectedMetrics.filter((item) => profitExposureFields.includes(item[1]) || item[1] === 'projected_future_full_loss_qty')} /></div>
        <section id="projection-basis-card" className="erp-projection-basis" aria-label="历史预测依据">
          <header className="erp-overview-heading"><div><p className="erp-time-label">按当前时间回看</p><h3 className="erp-section-heading">历史预测依据</h3></div><span className="erp-report-range">计算日 {calculatedDay ?? '—'}</span></header>
          <div className="erp-projection-window"><p className="op-projection-window erp-table-meta">样本：<span id="projection-sample-window">{text(projection.sample_start)} ~ {text(projection.sample_end)}</span></p><span className="erp-table-meta">跳过最近 {displayValue(projection.maturity_lag_days)} 天</span></div>
          <Metrics values={data.totals} meta={data.meta} metrics={projectedMetrics.filter((item) => ['projection_completed_basis_order_count', 'projection_completed_full_loss_order_count', 'completed_full_loss_rate'].includes(item[1]))} />
        </section>
      </Card.Content></Card>
    </div>
  </section>;
}
const priceLabels: Record<string, string> = { purchase: '采购价', originalSale: '销售价', paid: '实付价' };
function priceStatus(raw: unknown) { return { complete: '完整', partial: '部分覆盖', no_samples: '无样本' }[String(raw)] ?? text(raw); }

/** Dialog controls stay outside the table's row-focus ownership. Root/Button is
 * the standard Modal composition; restoring its opener must not re-enter a grid.
 * https://heroui.com/en/docs/react/components/modal (HeroUI 3.2.6, MIT).
 */
function PriceTip({ metric, stats, meta }: { metric: string; stats: RecordValue; meta: RecordValue }) {
  const fx = optionalRecord(meta.priceFx ?? meta.priceFX); const cost = optionalRecord(meta.priceCost);
  return <Modal.Root>
    <Button size="sm" variant="ghost" data-price-tip={metric} aria-label={`查看${priceLabels[metric]}统计口径`}>{priceLabels[metric]}口径</Button>
    <Modal.Backdrop><Modal.Container size="lg" scroll="inside"><Modal.Dialog><Modal.CloseTrigger aria-label="关闭价格说明" /><Modal.Header><Modal.Heading>{priceLabels[metric]}统计口径</Modal.Heading></Modal.Header><Modal.Body id="ops-tip" className="space-y-2">
      <p>来源：{metric === 'purchase' ? 'ROI 当前有效成本' : metric === 'originalSale' ? 'TikTok line_items.original_price' : 'TikTok line_items.sale_price'}。按件数加权平均值 / 中位数，当前经营窗口，已付款且排除赠品。</p>
      <p>覆盖：{priceStatus(stats.status)} · {displayValue(stats.observedQuantity)} / {displayValue(stats.eligibleQuantity)} 件</p><p>币种：{text(meta.priceCurrency ?? 'CNY')} · 汇率快照：{text(fx.snapshotId ?? fx.snapshot_id)}</p><p>成本基准：{text(cost.basisFingerprint)} · 计算时间：{text(meta.calculatedAt ?? meta.calculated_at)}</p>{stats.estimated === true && <p>≈ 表示服务端估算成本，非人工登记成本。</p>}
    </Modal.Body></Modal.Dialog></Modal.Container></Modal.Backdrop>
  </Modal.Root>;
}

export function PriceSummary({ data, supported, loading, error, kind }: { data?: Overview; supported: boolean | undefined; loading: boolean; error?: string; kind: 'sales' | 'purchase' }) {
  const all = optionalRecord(data?.totals.priceStats); const meta = data?.meta ?? {};
  const visiblePrices = Object.entries(priceLabels).filter(([metric]) => (metric === 'purchase') === (kind === 'purchase'));
  return <section id={kind === 'sales' ? 'price-summary' : 'price-summary-purchase'} hidden={supported !== true} className="erp-overview-prices space-y-2" aria-label={kind === 'sales' ? '销售价格' : '采购价格'} aria-busy={loading}>
    <span id={kind === 'sales' ? 'price-summary-status' : 'price-summary-purchase-status'} className={loading || error ? 'erp-table-meta' : 'sr-only'}>{loading ? '加载中…' : error ? `加载失败 · ${error}` : '已加载'}</span>
    <div role="group" aria-label={kind === 'sales' ? '销售价格口径说明' : '采购价格口径说明'} className="flex flex-wrap gap-1">
      {visiblePrices.map(([metric]) => <PriceTip key={metric} metric={metric} stats={optionalRecord(all[metric])} meta={meta} />)}
    </div>
    <Table variant="secondary"><Table.ScrollContainer className="erp-table-scroll"><Table.Content aria-label={kind === 'sales' ? '销售价格统计' : '采购价格统计'} className="erp-table-content erp-price-summary-table"><Table.Header><Table.Column isRowHeader>价格</Table.Column><Table.Column>均价</Table.Column><Table.Column>中位数</Table.Column><Table.Column>覆盖</Table.Column></Table.Header><Table.Body>{visiblePrices.map(([metric, label]) => { const value = optionalRecord(all[metric]); return <Table.Row key={metric} id={metric}><Table.Cell>{label}</Table.Cell>{['mean', 'median'].map((statistic) => <Table.Cell key={statistic} className="erp-table-number"><span id={`price-${metric}-${statistic}`}>{loading ? '加载中…' : error ? '—' : priceValue(value[statistic], metric === 'purchase' && value.estimated === true)}</span></Table.Cell>)}<Table.Cell><span id={`price-status-${metric}`}>{priceStatus(value.status)}</span></Table.Cell></Table.Row>; })}</Table.Body></Table.Content></Table.ScrollContainer></Table>
  </section>;
}

export function FeeFacts({ fee, dismissed, onDismiss }: { fee: RecordValue; dismissed: boolean; onDismiss: () => void }) {
  const labels: Record<string, string> = { user_override: '覆写', shop_estimate: '实测', baseline: '基线', mixed: '混合' };
  return <section id="fee-card" hidden={dismissed || !fee.source} data-source={text(fee.source)} className="space-y-2" aria-label="本次费率依据"><div className="flex flex-wrap items-center gap-3"><span id="fee-card-rate">佣金率 {displayPercent(fee.rate)}</span><strong id="fee-card-source">{labels[String(fee.source)] ?? text(fee.source)}</strong>{fee.degraded === true && <span id="fee-card-fallback" title={text(fee.fallback_message)}>已回退基线</span>}<Button id="fee-card-close" size="sm" variant="ghost" aria-label="关闭费率提示" onPress={onDismiss}>关闭</Button></div>
    <Disclosure><Disclosure.Heading><Disclosure.Trigger>费率依据<Disclosure.Indicator /></Disclosure.Trigger></Disclosure.Heading><Disclosure.Content><Disclosure.Body><div id="fee-card-estimate">{Array.isArray(fee.per_shop) && fee.per_shop.map((raw, index) => { const shop = optionalRecord(raw); const estimate = optionalRecord(shop.estimate); return <p key={index}>{text(shop.shop_name ?? shop.shop_pk)} · {shop.source === 'shop_estimate' ? `${text(estimate.kept_order_count)} 单 · 覆盖 ${displayPercent(estimate.kept_share)} · ${text(estimate.calculated_on)}` : shop.fallback_reason === 'stale_estimate' ? '快照过期' : text(shop.fallback_reason)}</p>; })}</div></Disclosure.Body></Disclosure.Content></Disclosure>
  </section>;
}

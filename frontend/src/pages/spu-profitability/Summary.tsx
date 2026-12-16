import { useState, type ReactNode } from 'react';
import { Button, Card, Modal, Tooltip } from '@heroui/react';
import { coverageHint } from '../../shared/forecast-quality';
import { optionalRecord, text, type Overview, type RecordValue } from './contracts';
import { REPORTING_TIME_LABEL } from '../../shared/reporting-time';
import { displayDecimal } from '../ad-daily/query';
import { forecastSourceDetails } from '../../shared/ForecastSources';

export const modelProfitLabel = '预测净利润 · V15';
export const modelProfitHint = `按订单创建日统计。已结算订单取实际贡献利润，未结清订单可按已确认的丢件等证据补估。使用模型时优先取今日盘中预测，暂无盘中批次时取越南昨日正式 V15 客观预测，正式批次未就绪时暂用昨日最后一次盘中预测。汇总扣除整店广告费，含未关联商品的消耗。明细按各 SPU 的销售额占比分摊同一订单的贡献利润，销售额缺失或为零时按件数分摊。商品广告费只扣一次。${coverageHint}订单均无法估值时显示 —。`;
const modelHints = {
  current_net_profit: '当前净收入减去当前采购成本和商品广告费。含未结清订单的估算收入，实际结算后会更新。',
  net_profit: modelProfitHint,
  projected_net_revenue: '与 V15 预测净利润采用同一批订单，按扣广告前的预计贡献利润加回预计货本计算。',
  projected_cogs_total: '预计最终计入的货本，按每单的核算或预测结果汇总。',
  forecast_ad_spend: '预计最终利润扣除所选店铺的整店广告费，含未关联商品的消耗。当前经营口径使用商品广告费。',
  spend: '当前经营范围内的商品广告消耗。预计最终利润使用整店广告费。',
};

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
function signedProfitClass(value: unknown): string | undefined {
  const polarity = numericPolarity(value);
  if (polarity === 'negative') return 'text-danger';
  if (polarity === 'positive') return 'text-accent';
}
function revenueClass(value: unknown): string | undefined {
  return numericPolarity(value) === 'negative' ? 'text-danger' : undefined;
}
function focusedProfitHint(data: Overview): string {
  if (data.meta.profit_basis !== 'model_projection') return '未收到 V15 预计净利润，本次显示 —。';
  return [
    '预计净利润按订单创建日汇总整店订单。已结算订单取实际贡献，未结清订单可按已确认的丢件等证据补估。使用模型时优先取今日盘中预测，暂无盘中批次时取越南昨日正式 V15 客观预测，正式批次未就绪时暂用昨日最后一次盘中预测，整店广告费只扣一次。明细表仅展示关注的 SPU。',
    '30/90 天样本用于预计净收入及全损风险等指标，不影响预计净利润。',
    coverageHint,
  ].filter(Boolean).join(' ');
}

function metricProfitClass(field: string, values: RecordValue): string | undefined {
  if (field === 'roi_real') return roiActualClass(values[field], values.roi_breakeven);
  if (field === 'ad_system_actual_roi') return roiActualClass(values[field], values.ad_system_breakeven_roi);
  if (field === 'current_net_profit') return signedProfitClass(values[field]);
  if (field === 'net_profit') return currentProfitClass(values.profit_status);
  if (field === 'net_revenue' || field === 'projected_net_revenue') return revenueClass(values[field]);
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
  ['退款数', 'refund_order_count', 'sum-refund-count'], ['退款率', 'refund_rate', 'sum-refund-rate', true], ['全损单', 'strict_full_loss_order_count', 'sum-loss-qty'], ['全损率', 'strict_full_loss_rate', 'sum-loss-rate', true],
  ['国内取消量', 'domestic_cancelled_order_count', 'sum-cancel-count'], ['国内取消率', 'cancel_rate', 'sum-cancel-rate', true], ['净利润', 'net_profit', 'sum-net-profit'], ['实际ROI', 'roi_real', 'sum-roi'],
  ['实际保本ROI', 'roi_breakeven', 'sum-roi-breakeven'], ['广告实际ROI', 'ad_system_actual_roi', 'sum-roi-ad-actual'], ['广告保本ROI', 'ad_system_breakeven_roi', 'sum-roi-ad'],
];
const projectedMetrics: [string, string, string, boolean?][] = [
  ['已送达样本单', 'projection_delivered_basis_order_count', 'sum-projection-delivered-basis-orders'], ['全损单', 'projection_delivered_full_loss_order_count', 'sum-projection-delivered-loss-orders'], ['订单全损率', 'delivered_full_loss_rate', 'sum-projection-delivered-full-loss-rate', true],
  ['未结算订单', 'unsettled_order_count', 'sum-unresolved-orders'], ['未结算已送达订单', 'delivered_unsettled_order_count', 'sum-delivered-unsettled-orders'], ['待完结风险订单', 'full_loss_exposure_unsettled_order_count', 'sum-full-loss-exposure-unsettled-orders'], ['预计未来新增全损件', 'projected_future_full_loss_qty', 'sum-projected-future-loss-qty'],
  ['预计净收入', 'projected_net_revenue', 'sum-projected-net-revenue'], ['预计净利润', 'projected_net_profit', 'sum-projected-net-profit'], ['预计ROI', 'projected_roi_real', 'sum-projected-roi'], ['预计保本ROI', 'projected_roi_breakeven', 'sum-projected-breakeven-roi'], ['预计广告ROI', 'projected_ad_system_actual_roi', 'sum-projected-ad-roi'], ['预计广告保本ROI', 'projected_ad_system_breakeven_roi', 'sum-projected-ad-breakeven-roi'],
];
/** Read-only explanations carried over from the approved metric contract; no
 * formula is executed here. Server presentation hints take precedence. */
export const metricHints: Record<string, string> = {
  gmv: '所选范围内的成交总额，未扣除退款。', cogs_total: '按各 SPU 当前采购单价计算，包含全部已确认全损货本，每件只计一次；汇总跟随经营范围，不受分页影响。', net_revenue: '所选范围内的净收入合计，缺失时显示 —。', strict_full_loss_cost: '全部已确认全损货本，包含符合条件的海外取消全损；已包含在采购成本中，不再额外扣除。',
  total_orders: '所选店铺、SPU 范围与经营窗口内按订单去重的总单量。汇总不能由当前页 SPU 行相加。', spend: '当前经营窗口的广告消耗，服务端按同一汇率快照换算为 CNY。', effective_order_count: '有效销售订单数减去其中退款订单数，由服务端去重。', effective_sales: '有效销售订单 GMV 减去退款金额，统一 CNY。',
  refund_order_count: '已完结退款关联的有效订单数，按订单去重。', refund_rate: '退款订单数占当前范围全部订单的比例；无有效分母显示 —。', strict_full_loss_order_count: '当前经营范围内符合终局物流全损，或海外暴露且最终全额退款的订单数。', strict_full_loss_rate: '全损订单数占当前范围全部订单的比例。',
  domestic_cancelled_order_count: '国内取消订单数，排除已归入海外全损的取消订单。', cancel_rate: '国内取消订单数占全部订单的比例，海外取消不重复进入分子。', net_profit: '当前净收入减去货本与广告消耗；已结算使用实际到账，未结算估算由服务端标记。', roi_real: '实际 ROI 使用服务端净收入、全损成本与广告消耗计算，无广告消耗显示 —。', roi_breakeven: '服务端计算的净利润为零时 ROI 临界值；无可解分母时显示 —。',
  ad_system_actual_roi: '广告实际ROI = 广告归因GMV ÷ 广告实际消耗；无广告消耗显示 —。', ad_system_breakeven_roi: '广告保本ROI = 广告归因GMV ÷ 最大可承受广告费。≈ 表示已知成本下限估算，结算外必要成本尚未完整纳入；无解显示 —。',
  projection_status: '预测可用性由服务端决定，不因切换样本天数自动视为可用。', projection_delivered_basis_order_count: '独立成熟样本窗口内有送达/签收证据的已付款订单数，包含已结算和已送达未结算，与当前经营日期窗口分开。', projection_delivered_full_loss_order_count: '同一已送达样本中全损的订单数：终局物流全损、到达海外/送达后最终全额退款，或完结退货退款（RETURN_AND_REFUND）的订单。', delivered_full_loss_rate: '全损订单数（已送达全损+退货退款）占已送达样本订单数的比例。', unsettled_order_count: '当前经营范围内尚未结算的订单数。', delivered_unsettled_order_count: '未结算但已送达或已完成的订单，不再预测未来拒收或配送失败。', full_loss_exposure_unsettled_order_count: '当前经营范围内尚未送达、尚未确认终局全损的未结算风险订单。', projected_future_full_loss_qty: '服务端按成熟样本风险率预测未来新增全损件数，不重复计入已经确认的损失。',
  projected_net_revenue: '服务端提供的预计最终净收入，已结算实际、已送达未结算估算与待完结风险池分开处理。', projected_net_profit: '当前经营范围的预计最终净利润；货本与广告不重复扣除。', projected_roi_real: '预计最终 ROI，仅在大盘展示，不作为单个 SPU 的预测。', projected_roi_breakeven: '服务端按预计净收入与保留货本给出的保本 ROI；样本不足或无解显示 —。', projected_ad_system_actual_roi: '预计广告 ROI 使用服务端归因 GMV 与广告消耗；不由浏览器调整归因金额。', projected_ad_system_breakeven_roi: '服务端给出的预计广告保本 ROI；分母不可用时显示 —。',
};
export function HintValue({ label, children, summary, detail = summary, context, className, textTrigger = false }: {
  label: string; children: string; summary: string; detail?: string; context?: string; className?: string; textTrigger?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const openDialog = () => setOpen(true);
  return <>
    <Tooltip delay={240} closeDelay={100} isDisabled={open}>
      {textTrigger ? <span role="button" tabIndex={0} className={`erp-metric-hint ${className ?? ''}`}
        aria-label={`查看${label}口径，${children}`} aria-haspopup="dialog" onClick={openDialog}
        onKeyDown={event => {
          if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); openDialog(); }
        }}>{children}</span>
        : <Button variant="ghost" className={`erp-metric-hint ${className ?? ''}`} aria-label={`查看${label}口径，${children}`}
          aria-haspopup="dialog" onPress={openDialog}>
          {children}
        </Button>}
      <Tooltip.Content placement="top" offset={8} className="erp-value-tooltip">
        <strong>{label}</strong>
        <span>{summary}</span>
        {context && <span className="erp-hint-context">{context}</span>}
      </Tooltip.Content>
    </Tooltip>
    {open && <Modal.Backdrop isOpen onOpenChange={setOpen}><Modal.Container scroll="inside"><Modal.Dialog>
      <Modal.CloseTrigger aria-label="关闭指标说明" />
      <Modal.Header><Modal.Heading>{label}口径</Modal.Heading></Modal.Header>
      <Modal.Body className="space-y-3"><p>{detail}</p>{context && <p className="whitespace-pre-line text-muted">{context}</p>}</Modal.Body>
    </Modal.Dialog></Modal.Container></Modal.Backdrop>}
  </>;
}

export function Metrics({ values, metrics = currentMetrics, prefix = '', meta = {}, labels = {}, missingNotes = {}, showHints = true }: { values: Overview['totals']; metrics?: typeof currentMetrics; prefix?: string; meta?: RecordValue; labels?: Record<string, string>; missingNotes?: Record<string, string>; showHints?: boolean }) {
  const presentation = optionalRecord(meta.presentation);
  const hints = optionalRecord(presentation.summary_hints);
  const pnl = optionalRecord(presentation.pnl_hints);
  const { forecast, advertising, coverage } = forecastSourceDetails(meta.sources, values.forecast_quality);
  return <dl className="erp-profit-metrics">{metrics.map(([originalLabel, field, id, percent]) => {
    const label = labels[field] ?? originalLabel;
    const missing = values[field] == null || values[field] === '';
    const projected = id === 'sum-projected-net-profit';
    const color = projected ? signedProfitClass(values[field]) : metricProfitClass(field, values);
    const amount = roiEstimatePrefix(field, values) + (percent ? displayPercent(values[field]) : displayValue(values[field]));
    const fallback = field === 'net_profit' ? pnl.net_profit : field === 'spend' ? pnl.ad_spend : field === 'cogs_total' ? pnl.cogs : undefined;
    const detail = text(hints[field] ?? fallback ?? metricHints[field]);
    const context = projected
      ? [forecast && `${forecast}（越南时间）`, coverage && [coverage.detail, coverage.estimated, coverage.missing].filter(Boolean).join(' · ')].filter(Boolean).join('\n')
      : field === 'spend' && advertising ? `${advertising}（越南时间）` : undefined;
    const note = missing ? missingNotes[field] : undefined;
    const summary = projected && (field === 'net_profit' || meta.profit_basis === 'model_projection')
      ? optionalRecord(meta.reportScope).kind === 'focused' ? detail : '已结算订单按实际贡献计算，未结清订单用 V15 预测或按订单证据补估。合计扣除整店广告费。'
      : detail;
    return <div key={field}>
      <dt>{label}</dt>
      <dd id={prefix + id} className={projected && values.forecast_quality?.missing_count ? `${color ?? ''} underline decoration-dotted underline-offset-4` : color}>
        {showHints ? <HintValue label={label} summary={note || summary} detail={note ? `${note}。${detail}` : detail} context={context}>{amount}</HintValue> : amount}
      </dd>
    </div>;
  })}</dl>;
}
const overviewLabels = { projected_future_full_loss_qty: '预计新增全损（件）', unsettled_order_count: '未结算', delivered_unsettled_order_count: '已送达未结算', full_loss_exposure_unsettled_order_count: '待完结风险' };
const currentRoiMetrics = currentMetrics.filter((item) => item[1].includes('roi'));
const projectedRoiMetrics = projectedMetrics.filter((item) => item[1].includes('roi'));
const profitExposureFields = ['unsettled_order_count', 'delivered_unsettled_order_count', 'full_loss_exposure_unsettled_order_count'];
const salesMetrics: typeof currentMetrics = [
  ['GMV', 'gmv', 'sum-gmv'], ['有效GMV', 'effective_sales', 'sum-sales'],
  ...currentMetrics.filter(([, field]) => field === 'total_orders' || field === 'effective_order_count'),
];
const costMetrics: typeof currentMetrics = [
  ['采购成本', 'cogs_total', 'sum-purchase-cost'],
  ['含全损成本', 'strict_full_loss_cost', 'sum-full-loss-cost'],
  ...currentMetrics.filter(([, field]) => field === 'spend'),
];
const legacyRiskMetrics = currentMetrics.filter(([, field]) => [
  'refund_order_count', 'refund_rate', 'strict_full_loss_order_count', 'strict_full_loss_rate',
  'domestic_cancelled_order_count', 'cancel_rate',
].includes(field));

function ProfitHeadline({ totals, meta, modelProfit, showMissingNote }: {
  totals: Overview['totals']; meta: RecordValue; modelProfit: boolean; showMissingNote: boolean;
}) {
  // Both V2 views use the model basis. Older fixtures can still render the legacy basis.
  const current: typeof currentMetrics = [
    ['当前净利润', modelProfit ? 'current_net_profit' : 'net_profit', 'sum-net-profit'],
    ['净收入', 'net_revenue', 'sum-net-revenue'],
  ];
  const projected: typeof currentMetrics = modelProfit ? [
    [modelProfitLabel, 'net_profit', 'sum-projected-net-profit'],
    ['预计净收入', 'projected_net_revenue', 'sum-projected-net-revenue'],
  ] : [['预计净利润', 'projected_net_profit', 'sum-projected-net-profit']];
  return <div className="erp-overview-comparison">
    <div role="group" aria-label="当前">
      <Metrics values={totals} meta={meta} metrics={current} missingNotes={showMissingNote ? { net_revenue: '缺少净收入合计，净利润按已有核算结果显示' } : undefined} />
    </div>
    <div role="group" aria-label="预计最终">
      <Metrics values={totals} meta={meta} metrics={projected} />
    </div>
  </div>;
}

function ProfitComparison({ totals, meta }: { totals: Overview['totals']; meta: RecordValue }) {
  return <div className="erp-overview-roi" role="group" aria-label="ROI对照">
    {[0, 2].map((offset) => {
      const [actual, breakeven] = currentRoiMetrics.slice(offset, offset + 2);
      return <section key={actual[1]} aria-label={`${actual[0]}与${breakeven[0]}对照`}>
        <Metrics values={totals} meta={meta} metrics={[actual, breakeven]} />
      </section>;
    })}
  </div>;
}

function ProfitHelp({ meta, modelTotals }: { meta: RecordValue; modelTotals?: Overview['totals'] }) {
  const modelProfit = Boolean(modelTotals);
  const adLabel = optionalRecord(meta.reportScope).kind === 'focused' ? '关注商品广告费' : '整店广告费';
  const presentation = optionalRecord(meta.presentation);
  const hints = optionalRecord(presentation.summary_hints);
  const pnl = optionalRecord(presentation.pnl_hints);
  const items = [
    ['当前净利润', modelProfit ? 'current_net_profit' : 'net_profit'], ['当前净收入', 'net_revenue'],
    ...(modelProfit ? [[modelProfitLabel, 'net_profit'], ['预计货本', 'projected_cogs_total'], [adLabel, 'forecast_ad_spend']] : []),
    // 2026-12-14 恢复 focused 页 V15 预计净利润：口径弹窗恢复预计净利润条目（统计投影其余条目保持下线）
    ...(modelProfit ? [] : [['预计净利润', 'projected_net_profit'] as const]),
    // ...(modelProfit ? [] : projectedRoiMetrics.map(([label, field]) => [label, field])),
    // ['预计净收入', 'projected_net_revenue'],
    ...currentRoiMetrics.map(([label, field]) => [label, field]),
    // ...projectedMetrics.filter(([, field]) => profitExposureFields.includes(field) || field === 'projected_future_full_loss_qty')
    //   .map(([label, field]) => [overviewLabels[field as keyof typeof overviewLabels] ?? label, field]),
  ];
  return <Modal.Root>
    <Tooltip delay={240}>
      <Button size="sm" isIconOnly variant="ghost" aria-label="查看利润与 ROI 口径">
        <svg width="17" height="17" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
          <circle cx="10" cy="10" r="8" /><path d="M10 9v6m0-10v2" />
        </svg>
      </Button>
      <Tooltip.Content>利润与 ROI 口径</Tooltip.Content>
    </Tooltip>
    <Modal.Backdrop><Modal.Container size="lg" scroll="inside"><Modal.Dialog>
      <Modal.CloseTrigger aria-label="关闭利润与 ROI 口径" />
      <Modal.Header><Modal.Heading>利润与 ROI 口径</Modal.Heading></Modal.Header>
      <Modal.Body>
        {modelTotals && <dl aria-label="利润扣减明细" className="grid grid-cols-2 gap-3 border-b border-default pb-3 tabular-nums">
          <div><dt>当前采购成本</dt><dd id="sum-current-cogs">{displayValue(modelTotals.cogs_total)}</dd></div>
          <div><dt>预计货本</dt><dd id="sum-projected-cogs">{displayValue(modelTotals.projected_cogs_total)}</dd></div>
          <div><dt>商品广告费</dt><dd id="sum-current-ad-spend">{displayValue(modelTotals.spend)}</dd></div>
          <div><dt>{adLabel}</dt><dd id="sum-forecast-ad-spend">{displayValue(modelTotals.forecast_ad_spend)}</dd></div>
        </dl>}
        <dl className="grid gap-3">{items.map(([label, field]) => <div key={field}>
          <dt className="font-semibold">{label}</dt>
          <dd>{text(hints[field] ?? (field === 'net_profit' ? pnl.net_profit : undefined) ?? metricHints[field])}</dd>
        </div>)}</dl>
      </Modal.Body>
    </Modal.Dialog></Modal.Container></Modal.Backdrop>
  </Modal.Root>;
}

export function Summary({ data, scope, dataPending, feeFacts, projectionControl, modelProfit = false }: { data: Overview; modelProfit?: boolean; scope?: string; dataPending?: boolean; feeFacts?: ReactNode; projectionControl?: ReactNode }) {
  // 2026-12-13 统计投影下线（逻辑保留待恢复）：投影 meta 与计算日仅被下线区块使用
  // const projection = optionalRecord(data.meta.projection);
  // const calculatedAt = typeof projection.calculated_at === 'string' ? new Date(projection.calculated_at) : undefined;
  // const calculatedDay = calculatedAt && Number.isFinite(calculatedAt.getTime()) ? reportingDate(calculatedAt) : null;
  // const sampleTitle = modelProfit ? '历史风险参考' : '历史预测依据';
  // const exposure = <div className="erp-profit-exposure"><Metrics values={data.totals} meta={data.meta} labels={overviewLabels} showHints={false} metrics={projectedMetrics.filter((item) => profitExposureFields.includes(item[1]) || item[1] === 'projected_future_full_loss_qty')} /></div>;
  const [expanded, setExpanded] = useState(true);
  const { totals, meta } = data;
  const report = optionalRecord(meta.reportScope);
  const focused = report.kind === 'focused';
  const riskMetrics: typeof currentMetrics = report.version === 2 ? [
    ...legacyRiskMetrics.slice(0, 2),
    ['其中退货退款', 'returnRefundOrderCount', 'sum-return-count'],
    ['退货退款率', 'returnRefundRate', 'sum-return-rate', true],
    ...legacyRiskMetrics.slice(2),
  ] : legacyRiskMetrics;
  const hints = focused ? { ...modelHints,
    net_profit: modelProfitHint.replace('汇总扣除整店广告费，含未关联商品的消耗。', '关注大盘只汇总完整名单在整单中的份额，并扣该范围商品广告费。'),
    forecast_ad_spend: '仅扣关注商品的广告费，不含未关联消耗。',
    spend: '所选日期内完整关注清单的商品广告消耗。',
  } : modelHints;
  const presentation = optionalRecord(meta.presentation);
  const profitMeta = { ...meta, presentation: {
    ...presentation, summary_hints: { ...optionalRecord(presentation.summary_hints), ...(modelProfit ? hints : { projected_net_profit: focusedProfitHint(data) }) },
  } };
  const { warnings, forecast, incomplete } = forecastSourceDetails(meta.sources, totals.forecast_quality);
  const missingBatch = optionalRecord(meta.sources).basis === 'missing';
  return <section id="summaries" className="erp-overview" aria-label="经营概览" aria-live="polite">
    <header className="erp-overview-heading">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <h2 className="erp-section-heading">{focused ? `重点关注（${report.focusedCount} 个 SPU）` : report.kind === 'shop' ? '全店' : report.kind === 'all' ? '全部授权店铺' : ''}经营概览</h2>
        <HintValue label="统计日期" className="erp-report-range" summary={`按${REPORTING_TIME_LABEL}统计，包含截止日。起止日期均为空时，统计全部历史（含今天）。金额单位为人民币。`}>
          {`${scope ?? '—'} · CNY`}
        </HintValue>
      </div>
      <div className="flex items-center gap-1">
        <ProfitHelp meta={profitMeta} modelTotals={modelProfit ? totals : undefined} />
        <Button size="sm" variant="secondary" aria-label={expanded ? '收起明细指标' : '展开明细指标'} aria-expanded={expanded} aria-controls="overview-details" onPress={() => setExpanded(!expanded)}>
          {expanded ? '收起' : '展开明细'}
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true" className={expanded ? 'rotate-180' : undefined}><path d="m3 6 5 5 5-5" stroke="currentColor" strokeWidth="1.5" /></svg>
        </Button>
      </div>
    </header>
    {focused && Number(report.idleCount) > 0 && <p className="erp-table-meta">{String(report.idleCount)} 个关注商品当期无活动，已保留在明细中。</p>}
    <Card className="erp-overview-panel">
      <div className="erp-overview-profit" aria-label="利润" role="group">
        <section>
          <h3>利润对比</h3>
          <ProfitHeadline totals={totals} meta={profitMeta} modelProfit={modelProfit} showMissingNote={!dataPending} />
        </section>
        <section>
          <h3>当前经营 ROI</h3>
          <ProfitComparison totals={totals} meta={profitMeta} />
        </section>
      </div>
      <div id="overview-details" className="erp-overview-grid" hidden={!expanded}>
        <section aria-label="销售">
          <h3>销售</h3>
          <Metrics values={totals} meta={meta} metrics={salesMetrics} />
        </section>
        <section aria-label="成本">
          <h3>成本</h3>
          <Metrics values={totals} meta={profitMeta} metrics={costMetrics} missingNotes={dataPending ? undefined : { cogs_total: '缺少采购成本合计，单件采购价不能代替总成本' }} />
          {feeFacts}
        </section>
        <section className="erp-order-risk" aria-label="订单风险">
          <h3>订单风险{report.version === 2 && <small> · 比率按总单量计算</small>}</h3>
          <Metrics values={totals} meta={meta} metrics={riskMetrics} />
        </section>
      </div>
    </Card>
    {(warnings || missingBatch) && <p className="text-sm font-medium text-danger">
      <span>{[missingBatch && forecast, warnings].filter(Boolean).join(' · ')}</span>
      {incomplete && <span className="block">{incomplete}</span>}
    </p>}
        {/* 2026-12-13 统计投影下线（逻辑保留待恢复）：敞口指标块隐藏
        {!modelProfit && exposure} */}
        {/* 2026-12-13 统计投影下线（逻辑保留待恢复）：历史预测依据卡整体隐藏
        <section id="projection-basis-card" className="erp-projection-basis" aria-label={sampleTitle}>
          <header className="erp-overview-heading">
            <div><p className="erp-time-label">按当前时间回看</p><h3 className="erp-section-heading">{sampleTitle}</h3></div>
            <div className="flex flex-wrap items-center gap-3">{modelProfit && projectionControl}<span className="erp-report-range">计算日 {calculatedDay ?? '—'}</span></div>
          </header>
          {modelProfit && <p className="erp-table-meta">回看天数仅用于全损风险参考，不影响 V15 预测净利润和预计净收入。</p>}
          <div className="erp-projection-window"><p className="op-projection-window erp-table-meta">样本：<span id="projection-sample-window">{text(projection.sample_start)} ~ {text(projection.sample_end)}</span></p><span className="erp-table-meta">跳过最近 {displayValue(projection.maturity_lag_days)} 天</span></div>
          <Metrics values={data.totals} meta={data.meta} metrics={projectedMetrics.filter((item) => ['projection_delivered_basis_order_count', 'projection_delivered_full_loss_order_count', 'delivered_full_loss_rate'].includes(item[1]))} />
          {modelProfit && <>
            <h4 className="mt-3 text-sm font-semibold">所选日期内的未结算订单及预计新增全损</h4>
            {exposure}
          </>}
        </section> */}
  </section>;
}
export function FeeFacts({ fee, dismissed, onDismiss }: { fee: RecordValue; dismissed: boolean; onDismiss: () => void }) {
  const labels: Record<string, string> = { shop_estimate: '实测', baseline: '基线', mixed: '混合' };
  const source = labels[String(fee.source)] ?? text(fee.source);
  const fallback = fee.degraded === true && fee.fallback_message ? text(fee.fallback_message) : '';
  return <section id="fee-card" hidden={dismissed || !fee.source} data-source={text(fee.source)} aria-label="本次佣金率">
    <div className="flex flex-wrap items-center">
      <span>佣金率</span>
      {fee.degraded === true && <span id="fee-card-fallback" className="text-danger">已回退基线</span>}
      <Button id="fee-card-close" size="sm" variant="ghost" isIconOnly aria-label="关闭费率提示" onPress={onDismiss}>×</Button>
      <span id="fee-card-rate"><HintValue label="佣金率" summary={[`本次佣金率采用${source}数据。`, fallback].filter(Boolean).join(' ')}>{displayPercent(fee.rate)}</HintValue></span>
    </div>
  </section>;
}

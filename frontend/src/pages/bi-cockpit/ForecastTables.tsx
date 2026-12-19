import type { ReactNode } from 'react';
import { useState } from 'react';
import { Button, Chip, Modal, Table, Tooltip } from '@heroui/react';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import type { ForecastMetrics, OutstandingProfitSnapshot } from './contracts';
import { formatInteger, formatMoney, toNumber } from './format';

const expectedCount = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const percentage = new Intl.NumberFormat('zh-CN', { style: 'percent', minimumFractionDigits: 2, maximumFractionDigits: 2 });

function rate(value: string | null) {
  const number = toNumber(value);
  return number === null ? '—' : percentage.format(number);
}

function amount(value: string | null, showSign = false) {
  const number = toNumber(value);
  const positive = number !== null && number > 0;
  const danger = showSign ? positive : number !== null && number < 0;
  return <span className={danger ? 'text-danger' : undefined}>
    {showSign && positive ? '+' : ''}{formatMoney(value).replace('¥-', '-¥')}
  </span>;
}

function withNote(primary: ReactNode, note: string) {
  return <>{primary}<span className="block text-xs font-normal text-muted">{note}</span></>;
}

function stage(value: string, count: number) {
  return withNote(amount(value), formatInteger(count) + ' 单');
}

type Column = [label: string, cell: (row: ForecastMetrics) => ReactNode, hint: string, minWidth?: number];
type Row = ForecastMetrics & { shopPk: number | null; shopName: string };

const forecast: Column[] = [
  ['未结清单数', m => formatInteger(m.outstandingOrderCount), '预测时仍未结清的订单，含此前日期创建的订单。之后结清的订单仍保留在本批复盘中。', 88],
  ['客观利润', m => <strong>{amount(m.expectedContributionCny)}</strong>, 'V15 逐单预测的最终贡献利润，合计包含未出账和账单处理中两部分。已考虑货本，未扣广告和固定费用。', 120],
  ['保守利润', m => amount(m.stressContributionCny), '从客观利润中扣除未出账成交额乘以本批压力系数的金额。处理中订单不再折减，实际利润仍可能更低。', 120],
  ['未出账', m => stage(m.unbilledContributionCny, m.unbilledOrderCount), '预测时尚无账单的订单。上方是结合履约和售后风险估算的贡献利润，下方是单数。', 120],
  ['账单处理中', m => stage(m.processingContributionCny, m.processingOrderCount), '预测时已有账单但尚未结清。按账单净额、退款情况和货本估算贡献利润，可能为负。', 112],
  ['未出账全损率', m => withNote(rate(m.unbilledFullLossRate), '预计全损 ' + expectedCount.format(Number(m.expectedFullLossOrderCount)) + ' 单'),
    '只对未出账订单取全损概率的平均值。各单概率相加得到预计全损单数，所以可以有小数。没有未出账订单时比率留空。', 136],
  ['V14 对照', m => amount(m.v14ContributionCny), '用上一版模型估算同一批订单，便于和 V15 客观利润比较。缺少任一订单的 V14 预测时显示横线。', 120],
  ['超 21 天单数', m => formatInteger(m.ageOver21OrderCount), '预测时距订单创建已超过 21 天且仍未结清的单数。按越南自然日计算，仍计入本批利润。', 96],
  ['成本回退行数', m => formatInteger(m.fallbackCostLineCount), '缺少可用手工价或匹配采购价，改用店铺中位价或默认价的商品行数。一笔订单可能有多行。', 104],
];

const signed: Column[] = [
  ['签收未结清', m => stage(m.signedOutstandingContributionCny, m.signedOutstandingOrderCount), '预测时已有签收记录的未结清订单，含签收后发生退款或部分售后的订单。', 112],
  ['签收未出账', m => stage(m.signedUnbilledContributionCny, m.signedUnbilledOrderCount), '已签收且预测时还没有账单的订单，计入上表的未出账部分。', 112],
  ['签收处理中', m => stage(m.signedProcessingContributionCny, m.signedProcessingOrderCount), '已签收且预测时已有账单、尚未结清的订单，计入上表的账单处理中部分。', 112],
  ['签收未出账全损率', m => rate(m.signedUnbilledFullLossRate), '仅对已签收且未出账的订单取全损概率的平均值。没有这类订单时显示横线。', 128],
  ['售后申请风险单数', m => formatInteger(m.signedApplicationRiskOrderCount), '签收未出账订单中，预测时仍处于普通签收阶段且有进行中售后申请的单数。申请不一定导致全损。', 128],
];

function confirmation(m: ForecastMetrics) {
  if (m.outstandingOrderCount === 0) return '无未结清订单';
  if (m.confirmedOrderCount === 0) return '待确认';
  const complete = m.confirmedOrderCount === m.outstandingOrderCount;
  return <Chip size="sm" variant="soft" color={complete ? 'success' : 'warning'}>
    <Chip.Label>{complete ? '全部确认' : '部分确认'}</Chip.Label>
  </Chip>;
}

function coverage(m: ForecastMetrics) {
  return withNote(rate(m.confirmationRate), formatInteger(m.confirmedOrderCount) + ' / ' + formatInteger(m.outstandingOrderCount) + ' 单');
}

const progress: Column[] = [
  ['结算状态', confirmation, '按本行原批次订单核对。账单重开时，之前已确认的订单可能重新回到待核状态。', 104],
  ['确认覆盖率', coverage, '截至核对时点，已确认实际利润的单数占原批次单数的比例。按订单数计算，不能用来判断预测准确率。', 128],
];
const waiting: Column[] = [
  ['待出账', m => formatInteger(m.pendingOrderCount), '最新核对时尚无可用于确认的账单，仍需等待结算结果。'],
  ['有账待核', m => formatInteger(m.provisionalOrderCount), '已有关联账单，但付款状态、售后结果或成本等仍待核实。暂不计入实际利润。'],
  ['缺少记录', m => formatInteger(m.missingObservationCount), '没有适用于本批次的结算记录。只有预测截止前的旧确认记录时，也不能用于本批复盘。'],
];
const direction = '偏差为预测减实际，正数表示高估，负数表示低估。';
const finalAmounts: Column[] = [
  ['整批实际利润', m => amount(m.actualContributionCny), '本行原批次全部订单确认后的实际贡献利润，已考虑结算净额与实际消耗的货本，未扣广告和固定费用。', 112],
  ['客观偏差', m => amount(m.expectedMinusActualCny, true), '整批客观利润减去整批实际利润。例如 +¥100 表示高估了 100 元。', 112],
  ['保守偏差', m => amount(m.stressMinusActualCny, true), '整批保守利润减去整批实际利润。正数表示实际利润低于保守预测。', 104],
  ['V14 偏差', m => amount(m.v14MinusActualCny, true), '整批 V14 对照减去整批实际利润。缺少任一订单的 V14 预测时显示横线。', 104],
];

const matched: Column[] = [
  ['已确认单数', m => formatInteger(m.confirmedOrderCount), '本行可核实实际贡献利润的订单数。此表只列有确认订单的店铺，包括已全部确认的店铺。', 88],
  ['原客观预测', m => amount(m.matchedExpectedCny), '只取已确认订单在所选批次中的客观预测，与右侧实际利润逐单对应。', 120],
  ['实际利润', m => <strong>{amount(m.matchedActualCny)}</strong>, '仅汇总已确认订单的实际贡献利润。不要与全批次预测直接相减。', 120],
  ['客观偏差', m => amount(m.matchedExpectedMinusActualCny, true), '已确认订单的原客观预测减去同一批订单的实际利润。正数表示高估。', 112],
  ['保守偏差', m => amount(m.matchedStressMinusActualCny, true), '已确认订单的原保守预测减去同一批订单的实际利润。负数表示低估。', 104],
  ['V14 偏差', m => amount(m.matchedV14MinusActualCny, true), '已确认订单的 V14 预测减去同一批订单的实际利润。其中任一订单缺少 V14 预测时显示横线。', 104],
];

function ColumnHelp({ label, hint }: { label: string; hint: string }) {
  const [open, setOpen] = useState(false);
  return <>
    <Tooltip delay={240} closeDelay={100} isDisabled={open}>
      <Button size="sm" variant="ghost" className="min-w-0 cursor-help rounded-sm px-0 font-semibold underline decoration-dotted decoration-muted underline-offset-4"
        aria-haspopup="dialog" onPress={() => setOpen(true)}>{label}</Button>
      <Tooltip.Content placement="top" className="max-w-[min(20rem,calc(100vw-32px))] px-3 py-2 text-sm leading-relaxed whitespace-normal">
        {hint}
      </Tooltip.Content>
    </Tooltip>
    {open && <Modal.Backdrop isOpen onOpenChange={setOpen}>
      <Modal.Container><Modal.Dialog>
        <Modal.CloseTrigger aria-label="关闭指标说明" />
        <Modal.Header><Modal.Heading>{label}</Modal.Heading></Modal.Header>
        <Modal.Body>{hint}</Modal.Body>
      </Modal.Dialog></Modal.Container>
    </Modal.Backdrop>}
  </>;
}

function ForecastSummary({ totals: m }: { totals: ForecastMetrics }) {
  const values = [
    ['未结清单数', formatInteger(m.outstandingOrderCount), '预测时的订单'],
    ['客观利润', amount(m.expectedContributionCny), 'V15 预计贡献'],
    ['保守利润', amount(m.stressContributionCny), '未出账部分折减后'],
    ['确认覆盖率', rate(m.confirmationRate), '已确认 ' + formatInteger(m.confirmedOrderCount) + ' 单'],
  ] as const;
  return <dl aria-label="本批概览" className="grid grid-cols-2 gap-px overflow-hidden rounded-xl border border-default bg-default tabular-nums lg:grid-cols-4">
    {values.map(([label, value, note]) => <div key={label} className="bg-surface px-3 py-3 sm:px-5">
      <dt className="text-sm text-muted">{label}</dt>
      <dd className="text-lg font-semibold sm:text-2xl">{value}</dd>
      <dd className="text-xs text-muted">{note}</dd>
    </div>)}
  </dl>;
}

function ForecastTable({ title, note, rows, columns, contentMinWidth }: { title: string; note: string; rows: Row[]; columns: Column[]; contentMinWidth: string }) {
  return <section className="grid min-w-0 gap-2">
    <h2 className="text-base font-semibold">{title}</h2>
    <p className="text-sm text-muted">{note}</p>
    <VirtualizedTable
      variant="secondary"
      className="erp-table"
      aria-label={title}
      contentClassName={'w-full whitespace-nowrap text-right text-sm tabular-nums ' + contentMinWidth}
      scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': title + '表格滚动区域', tabIndex: 0 }}
    >
      <Table.Header className="bg-default/40">
        <Table.Column isRowHeader className="bg-surface px-3 text-left">店铺</Table.Column>
        {columns.map(([label, , hint, minWidth]) => <Table.Column key={label} minWidth={minWidth} className="px-3 py-1">
          <ColumnHelp label={label} hint={hint} />
        </Table.Column>)}
      </Table.Header>
      <Table.Body>{rows.map(row => <Table.Row key={row.shopPk ?? 'all'} id={row.shopPk ?? 'all'}
        className={'border-t border-default ' + (row.shopPk === null ? 'bg-accent/5 font-semibold' : 'hover:bg-default/30')}>
        {/* 单元格宽度跟随列布局：不设 max-w，否则列比它宽时单元格填不满，表头与数据格宽度不一致。 */}
        <Table.Cell className="truncate bg-surface px-3 text-left">
          <span className="block truncate" title={row.shopName}>{row.shopName}</span>
        </Table.Cell>
        {columns.map(([label, cell]) => <Table.Cell key={label} className="px-3 py-2">{cell(row)}</Table.Cell>)}
      </Table.Row>)}</Table.Body>
    </VirtualizedTable>
  </section>;
}

export default function ForecastTables({ snapshot }: { snapshot: OutstandingProfitSnapshot }) {
  const { totals } = snapshot;
  if (!totals) return null;
  const rows = [{ ...totals, shopPk: null, shopName: '总计' }, ...snapshot.rows];
  const confirmed = rows.filter(m => m.confirmedOrderCount > 0);
  const incomplete = totals.confirmedOrderCount < totals.outstandingOrderCount;
  const hasFinal = confirmed.some(m => m.confirmedOrderCount === m.outstandingOrderCount);
  const reconciliation = [...progress, ...(incomplete ? waiting : []), ...(hasFinal ? finalAmounts : [])];
  const reviewNote = incomplete ? '按最新核对结果列出未确认原因。每行全部确认后才显示整批实际利润与偏差。'
    : totals.outstandingOrderCount ? '本批订单已全部确认。' + direction : '本批没有未结清订单，无需复盘。';
  return <>
    <ForecastSummary totals={totals} />
    <ForecastTable title="各店预计最终利润" columns={forecast} rows={rows} contentMinWidth="min-w-[69rem]"
      note="客观利润包含未出账和账单处理中两部分。保守利润不保证下限。悬停或点击虚线表头查看说明。" />
    <div className="grid min-w-0 gap-2">
      <ForecastTable title="整批结算复盘" columns={reconciliation} rows={rows} note={reviewNote} contentMinWidth="min-w-[1024px]" />
      {incomplete && !confirmed.length && <p className="text-sm text-muted">
        本批还没有订单确认实际利润。可选择更早的收盘日期查询，或稍后重新核对。
      </p>}
    </div>
    {incomplete && confirmed.length > 0 && <ForecastTable title="部分确认批次 · 仅核对已确认订单" columns={matched} rows={confirmed} contentMinWidth="min-w-[768px]"
      note={'仅比较同一批已确认订单，不能推算整批结果。' + direction} />}
    <ForecastTable title="已签收订单" columns={signed} rows={rows} contentMinWidth="min-w-[704px]"
      note="仅列预测时已签收的部分，金额已计入各店客观利润。" />
  </>;
}

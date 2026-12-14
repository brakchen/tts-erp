import Hint from './Hint';
import type { ReactNode } from 'react';
import { Chip } from '@heroui/react';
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

type Column = [string, (row: ForecastMetrics) => ReactNode];
type Row = ForecastMetrics & { shopPk: number | null; shopName: string };

const forecast: Column[] = [
  ['未结清单数', m => formatInteger(m.outstandingOrderCount)],
  ['客观利润', m => <strong>{amount(m.expectedContributionCny)}</strong>],
  ['保守利润', m => amount(m.stressContributionCny)],
  ['未出账全损率', m => withNote(rate(m.unbilledFullLossRate), '预计全损 ' + expectedCount.format(Number(m.expectedFullLossOrderCount)) + ' 单')],
  ['未出账', m => stage(m.unbilledContributionCny, m.unbilledOrderCount)],
  ['账单处理中', m => stage(m.processingContributionCny, m.processingOrderCount)],
  ['V14 对照', m => amount(m.v14ContributionCny)],
  ['超 21 天单数', m => formatInteger(m.ageOver21OrderCount)],
  ['成本回退行数', m => formatInteger(m.fallbackCostLineCount)],
];

const signed: Column[] = [
  ['签收未结清', m => stage(m.signedOutstandingContributionCny, m.signedOutstandingOrderCount)],
  ['签收未出账', m => stage(m.signedUnbilledContributionCny, m.signedUnbilledOrderCount)],
  ['签收未出账全损率', m => rate(m.signedUnbilledFullLossRate)],
  ['签收处理中', m => stage(m.signedProcessingContributionCny, m.signedProcessingOrderCount)],
  ['售后申请风险单数', m => formatInteger(m.signedApplicationRiskOrderCount)],
];

function confirmation(m: ForecastMetrics) {
  if (m.outstandingOrderCount === 0) return '无未结清订单';
  if (m.confirmedOrderCount === 0) return '待确认';
  const complete = m.confirmedOrderCount === m.outstandingOrderCount;
  return <Chip size="sm" variant="soft" color={complete ? 'success' : 'warning'}>
    <Chip.Label>{complete ? '全部确认' : '部分确认'}</Chip.Label>
  </Chip>;
}

const reconciliation: Column[] = [
  ['结算状态', confirmation],
  ['确认覆盖率', m => withNote(rate(m.confirmationRate), formatInteger(m.confirmedOrderCount) + ' / ' + formatInteger(m.outstandingOrderCount) + ' 单')],
  ['整批实际利润', m => amount(m.actualContributionCny)],
  ['客观偏差', m => amount(m.expectedMinusActualCny, true)],
  ['保守偏差', m => amount(m.stressMinusActualCny, true)],
  ['V14 偏差', m => amount(m.v14MinusActualCny, true)],
];

const matched: Column[] = [
  ['已确认单数', m => formatInteger(m.confirmedOrderCount)],
  ['子集实际利润', m => amount(m.matchedActualCny)],
  ['子集客观偏差', m => amount(m.matchedExpectedMinusActualCny, true)],
  ['子集保守偏差', m => amount(m.matchedStressMinusActualCny, true)],
  ['子集 V14 偏差', m => amount(m.matchedV14MinusActualCny, true)],
];

function ForecastTable({ title, note, rows, columns }: { title: string; note: string; rows: Row[]; columns: Column[] }) {
  return <section className="grid min-w-0 gap-2">
    <div className="flex items-center gap-2">
      <h2 className="text-base font-semibold">{title}</h2>
      <Hint label="计算说明" detail={note} />
    </div>
    <div className="erp-table erp-table-scroll" tabIndex={0} role="region" aria-label={title + '表格滚动区域'}>
      <table className="w-full whitespace-nowrap text-right text-sm tabular-nums">
        <caption className="sr-only">{title}</caption>
        <thead className="bg-default/40"><tr>
          <th scope="col" className="sticky left-0 z-10 bg-surface px-3 text-left">店铺</th>
          {columns.map(([label]) => <th key={label} scope="col" className="px-3 py-2">{label}</th>)}
        </tr></thead>
        <tbody>{rows.map(row => <tr key={row.shopPk ?? 'all'}
          className={'border-t border-default ' + (row.shopPk === null ? 'bg-default/30 font-semibold' : '')}>
          <th scope="row" className="sticky left-0 z-10 max-w-36 truncate bg-surface px-3 text-left" title={row.shopName}>{row.shopName}</th>
          {columns.map(([label, cell]) => <td key={label} className="px-3 py-2">{cell(row)}</td>)}
        </tr>)}</tbody>
      </table>
    </div>
  </section>;
}

export default function ForecastTables({ snapshot }: { snapshot: OutstandingProfitSnapshot }) {
  if (!snapshot.totals) return null;
  const rows = [{ ...snapshot.totals, shopPk: null, shopName: '总计' }, ...snapshot.rows];
  const partial = rows.filter(m => m.confirmedOrderCount > 0 && m.confirmedOrderCount < m.outstandingOrderCount);
  return <>
    <ForecastTable title="各店预计最终利润" columns={forecast} rows={rows}
      note="保守利润按未出账 GMV 扣除压力金额，不保证下界。全损率只统计未出账订单，处理中沿用账单估值。" />
    <ForecastTable title="已签收订单" columns={signed} rows={rows}
      note="以下为未结清订单中的已签收部分，金额按客观利润展示，已计入上表。" />
    <ForecastTable title="整批结算复盘" columns={reconciliation} rows={rows}
      note="同一批订单全部确认后才显示整批实际与偏差。偏差＝预测减实际，正数为高估，负数为低估。" />
    {partial.length > 0 && <ForecastTable title="部分确认批次 · 仅核对已确认订单" columns={matched} rows={partial}
      note="只比较已确认订单的原预测与实际。总计包含所有店铺已确认的订单，不能据此推断未确认部分。" />}
  </>;
}

import { Table } from '@heroui/react';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import type { CockpitSeriesPoint } from './contracts';
import { formatInteger, formatMoney, formatRoi } from './format';

export default function SeriesDataTable({ id, kind, rows }: {
  id: string;
  kind: 'trend' | 'roi';
  rows: CockpitSeriesPoint[];
}) {
  const trend = kind === 'trend';
  return <details className="min-w-0 text-sm">
    <summary className="cursor-pointer text-muted">查看等价数据表</summary>
    <VirtualizedTable
      variant="secondary"
      className="erp-table mt-3"
      id={id}
      aria-label={trend ? '每日经营趋势数据' : '每日 ROI 数据'}
      contentClassName="erp-table-content min-w-[48rem]"
      scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': `${trend ? '每日经营趋势' : '每日 ROI'}表格滚动区域`, tabIndex: 0 }}
    >
      <Table.Header className="erp-table-head">
        <Table.Column className="erp-table-column" isRowHeader>日期</Table.Column>
        {trend ? <>
          <Table.Column className="erp-table-column erp-table-number">GMV</Table.Column>
          <Table.Column className="erp-table-column erp-table-number">净利润</Table.Column>
          <Table.Column className="erp-table-column erp-table-number">预测净利润</Table.Column>
          <Table.Column className="erp-table-column erp-table-number">广告消耗</Table.Column>
          <Table.Column className="erp-table-column erp-table-number">订单数</Table.Column>
        </> : <>
          <Table.Column className="erp-table-column erp-table-number">实际 ROI</Table.Column>
          <Table.Column className="erp-table-column erp-table-number">实际保本 ROI</Table.Column>
          <Table.Column className="erp-table-column erp-table-number">广告系统实际 ROI</Table.Column>
          <Table.Column className="erp-table-column erp-table-number">广告系统保本 ROI</Table.Column>
        </>}
      </Table.Header>
      <Table.Body className="erp-table-body">
        {rows.map((row) => <Table.Row key={row.date} id={row.date} className="erp-table-row">
          <Table.Cell className="erp-table-cell erp-table-row-heading">{row.date}</Table.Cell>
          {trend ? <>
            <Table.Cell className="erp-table-cell erp-table-number">{formatMoney(row.gmv)}</Table.Cell>
            <Table.Cell className="erp-table-cell erp-table-number">{formatMoney(row.net_profit)}</Table.Cell>
            <Table.Cell className="erp-table-cell erp-table-number">{formatMoney(row.forecast_profit)}</Table.Cell>
            <Table.Cell className="erp-table-cell erp-table-number">{formatMoney(row.ad_spend)}</Table.Cell>
            <Table.Cell className="erp-table-cell erp-table-number">{formatInteger(row.order_count)}</Table.Cell>
          </> : <>
            <Table.Cell className="erp-table-cell erp-table-number">{formatRoi(row.roi_real)}</Table.Cell>
            <Table.Cell className="erp-table-cell erp-table-number">{formatRoi(row.roi_breakeven)}</Table.Cell>
            <Table.Cell className="erp-table-cell erp-table-number">{formatRoi(row.ad_system_actual_roi)}</Table.Cell>
            <Table.Cell className="erp-table-cell erp-table-number">{formatRoi(row.ad_system_breakeven_roi)}</Table.Cell>
          </>}
        </Table.Row>)}
      </Table.Body>
    </VirtualizedTable>
  </details>;
}

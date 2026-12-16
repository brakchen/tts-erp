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
    <div className="erp-table erp-table-scroll mt-3" role="region" aria-label={`${trend ? '每日经营趋势' : '每日 ROI'}表格滚动区域`} tabIndex={0}>
      <table id={id} aria-label={trend ? '每日经营趋势数据' : '每日 ROI 数据'} className="erp-table-content min-w-[48rem]">
        <thead className="erp-table-head"><tr>
          <th scope="col" className="erp-table-column">日期</th>
          {trend ? <>
            <th scope="col" className="erp-table-column erp-table-number">GMV</th>
            <th scope="col" className="erp-table-column erp-table-number">净利润</th>
            <th scope="col" className="erp-table-column erp-table-number">预测净利润</th>
            <th scope="col" className="erp-table-column erp-table-number">广告消耗</th>
            <th scope="col" className="erp-table-column erp-table-number">订单数</th>
          </> : <>
            <th scope="col" className="erp-table-column erp-table-number">实际 ROI</th>
            <th scope="col" className="erp-table-column erp-table-number">实际保本 ROI</th>
            <th scope="col" className="erp-table-column erp-table-number">广告系统实际 ROI</th>
            <th scope="col" className="erp-table-column erp-table-number">广告系统保本 ROI</th>
          </>}
        </tr></thead>
        <tbody>{rows.map((row) => <tr key={row.date} className="erp-table-row">
          <th scope="row" className="erp-table-cell erp-table-row-heading">{row.date}</th>
          {trend ? <>
            <td className="erp-table-cell erp-table-number">{formatMoney(row.gmv)}</td>
            <td className="erp-table-cell erp-table-number">{formatMoney(row.net_profit)}</td>
            <td className="erp-table-cell erp-table-number">{formatMoney(row.forecast_profit)}</td>
            <td className="erp-table-cell erp-table-number">{formatMoney(row.ad_spend)}</td>
            <td className="erp-table-cell erp-table-number">{formatInteger(row.order_count)}</td>
          </> : <>
            <td className="erp-table-cell erp-table-number">{formatRoi(row.roi_real)}</td>
            <td className="erp-table-cell erp-table-number">{formatRoi(row.roi_breakeven)}</td>
            <td className="erp-table-cell erp-table-number">{formatRoi(row.ad_system_actual_roi)}</td>
            <td className="erp-table-cell erp-table-number">{formatRoi(row.ad_system_breakeven_roi)}</td>
          </>}
        </tr>)}</tbody>
      </table>
    </div>
  </details>;
}

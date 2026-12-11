import ReactEChartsCore from 'echarts-for-react/lib/core';
import * as echarts from 'echarts/core';
import { BarChart, LineChart } from 'echarts/charts';
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import { displayDifference, formatValue, metrics, valueOf, type ComparisonRow, type Metric } from './comparison';

echarts.use([BarChart, LineChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer]);
const style = { height: 178, width: '100%' };
const tooltip = { trigger: 'axis', renderMode: 'richText', confine: true };
export default function ComparisonCharts({ rows, row, metric, all }: {
  rows: ComparisonRow[]; row: ComparisonRow; metric: Metric; all: boolean;
}) {
  const shops = rows.filter(r => r.shopPk !== null);
  const bars = shops.map(r => all ? valueOf(r.current[metric]) : displayDifference(r, metric));
  const title = metrics[metric];
  const compareProfit = metric === 'forecast';
  const periodOnly = !compareProfit && row.days.length <= 1;
  const label = row.name + ' · ' + (compareProfit ? '每日净利与预测净利对比' : (periodOnly ? '期间' : '每日') + title);
  const line = compareProfit ? {
    legend: { data: ['净利', '预测净利'], right: 2, top: 0 },
    xAxis: { type: 'category', data: row.days.map(p => p.date.slice(5)) },
    series: (['profit', 'forecast'] as const).map((key, index) => ({
      type: 'line', name: metrics[key], showSymbol: row.days.length < 10,
      connectNulls: false, lineStyle: { type: index === 0 ? 'solid' : 'dashed' },
      data: row.days.map(p => valueOf(p.values[key])),
    })),
  } : periodOnly ? {
    xAxis: { type: 'category', data: all ? ['本期'] : ['上期', '本期'] },
    series: [{ type: 'bar', barMaxWidth: 40, data: [
      ...(all ? [] : [valueOf(row.previous?.[metric])]), valueOf(row.current[metric]),
    ] }],
  } : {
    legend: { data: all ? ['本期'] : ['本期', '上期'], right: 2, top: 0 },
    xAxis: { type: 'category', data: row.days.map((p, i) =>
      all ? p.date.slice(5) : p.date.slice(5) + ' / ' + (row.previousDays[i]?.date.slice(5) ?? '—')) },
    series: [
      { type: 'line', name: '本期', showSymbol: row.days.length < 10, data: row.days.map(p => valueOf(p.values[metric])) },
      ...(all ? [] : [{ type: 'line', name: '上期', lineStyle: { type: 'dashed' },
        showSymbol: false, data: row.previousDays.map(p => valueOf(p.values[metric])) }]),
    ],
  };
  return <div data-comparison-charts className="grid min-w-0 gap-3 lg:grid-cols-2">
    <section className="min-w-0 rounded-xl border border-default px-3 pt-2">
      <h3 className="text-sm font-semibold">各店{title}{all ? '' : '变化'}</h3>
      <div role="img" aria-label={'各店' + title + (all ? '' : '较上期差额')}>
        <ReactEChartsCore echarts={echarts} notMerge style={style} option={{ animation: false, tooltip,
          grid: { top: 8, left: 5, right: 44, bottom: 3, containLabel: true },
          xAxis: { type: 'value' }, yAxis: { type: 'category', inverse: true, data: shops.map(r => r.name),
            axisLabel: { width: 80, overflow: 'truncate' } },
          series: [{ type: 'bar', barMaxWidth: 14, data: bars.map(n => ({ value: n,
            itemStyle: { color: (n ?? 0) < 0 ? '#b45350' : '#348879' },
            label: { show: n !== null, position: (n ?? 0) < 0 ? 'insideLeft' : 'right', formatter: formatValue(n, metric, !all) },
          })) }],
        }} />
      </div>
    </section>
    <section className="min-w-0 rounded-xl border border-default px-3 pt-2">
      <h3 className="text-sm font-semibold">{label}</h3>
      <div role="img" aria-label={label}><ReactEChartsCore echarts={echarts} notMerge style={style} option={{
        animation: false, tooltip, color: ['#5149d8', '#8b93a2'], grid: { top: 30, left: 5, right: 14, bottom: 3, containLabel: true },
        yAxis: { type: 'value' }, ...line,
      }} /></div>
    </section>
  </div>;
}

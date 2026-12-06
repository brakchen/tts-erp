import { useEffect, useMemo, useRef, useState } from 'react';
import uPlot from 'uplot';
import UplotReact from 'uplot-react';
import 'uplot/dist/uPlot.min.css';
import type { CockpitSeriesPoint } from './contracts';
import { formatCompact, toNumber } from './format';

export type TrendMetric = 'gmv' | 'order_count' | 'ad_spend';

const METRIC_LABELS: Record<TrendMetric, string> = {
  gmv: 'GMV（CNY）',
  order_count: '订单数',
  ad_spend: '广告花费（CNY）',
};

/** Presentation adapter only: uPlot owns drawing and lifecycle. */
export default function CockpitTrend({ rows, metric }: { rows: CockpitSeriesPoint[]; metric: TrendMetric }) {
  const container = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const element = container.current;
    if (!element) return;
    const update = () => setWidth(Math.max(0, Math.floor(element.getBoundingClientRect().width)));
    update();
    const observer = new ResizeObserver(update);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const data = useMemo<uPlot.AlignedData>(() => [
    rows.map((row) => Date.parse(`${row.date}T00:00:00Z`) / 1000),
    rows.map((row) => (metric === 'order_count' ? row.order_count : toNumber(metric === 'gmv' ? row.gmv : row.ad_spend))),
  ], [rows, metric]);
  const base = useMemo(() => {
    const accent = getComputedStyle(document.documentElement).getPropertyValue('--accent').trim();
    const font = '12px ' + getComputedStyle(document.documentElement).getPropertyValue('--sans').trim();
    return {
      height: 280,
      legend: { show: false },
      cursor: { drag: { x: false, y: false } },
      scales: { x: { time: true }, y: { range: (_plot: uPlot, min: number, max: number) => [Math.min(0, min), max === min ? min + 1 : max] as [number, number] } },
      axes: [
        { font, incrs: [86400, 172800, 604800, 1209600, 2592000], values: (_plot: uPlot, splits: number[]) => splits.map((value) => new Date(value * 1000).toISOString().slice(5, 10)) },
        { font, size: 64, values: (_plot: uPlot, splits: number[]) => splits.map((value) => formatCompact(String(value))) },
      ],
      series: [
        { label: '日期' },
        { label: METRIC_LABELS[metric], stroke: accent, width: 2, points: { show: false } },
      ],
    };
  }, [metric]);
  const options = useMemo<uPlot.Options>(() => ({ ...base, width }), [base, width]);
  return <div ref={container} className="erp-cockpit-trend min-w-0 w-full" role="img" aria-label={`${METRIC_LABELS[metric]}趋势，共 ${rows.length} 天`}>
    {width > 0 && <UplotReact options={options} data={data} />}
  </div>;
}

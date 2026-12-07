import type { DataZoomComponentOption } from 'echarts/components';

/**
 * Shared zoom configuration for the cockpit charts.
 * The date axis and the money axis (left y) zoom together; the order-count axis
 * (right y, yAxisIndex 1) keeps its automatic scale because the two axes carry
 * different units. `filterMode: 'none'` clips out-of-window points instead of
 * removing them, so the money curve stays connected.
 */
export function buildZoomOptions(): DataZoomComponentOption[] {
  return [
    { type: 'inside', xAxisIndex: 0 },
    { type: 'slider', xAxisIndex: 0 },
    { type: 'inside', yAxisIndex: 0, filterMode: 'none' },
    { type: 'slider', yAxisIndex: 0, orient: 'vertical', filterMode: 'none' },
  ];
}

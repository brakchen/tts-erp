import type { DataZoomComponentOption } from 'echarts/components';

/**
 * Grid insets shared by the cockpit charts.
 *
 * ECharts 6 does not shrink the grid to make room for the dataZoom sliders: the
 * sliders are laid out against the chart container, so they land on top of the
 * axis labels unless the grid reserves space for them. The reserved space below
 * is derived from the ECharts 6.1.0 slider defaults
 * (`component/dataZoom/SliderZoomView._resetLocation`):
 *
 * - Bottom slider (date axis): a `DEFAULT_FILLER_SIZE` (30px) track plus a
 *   `DEFAULT_MOVE_HANDLE_SIZE` (7px) drag strip, with `defaultLocationEdgeGap`
 *   (15px) kept below them, so the slider starts 52px above the container
 *   bottom. The date labels have to end above that line.
 * - Vertical slider (money axis): ECharts lays it out against the right edge of
 *   the container (`right: defaultLocationEdgeGap`, width
 *   `DEFAULT_FILLER_SIZE`) and the drag strip sticks out 7px further left, so
 *   the slider starts 45px before the container's right edge. The order-count
 *   axis labels live in that band.
 *
 * `grid.containLabel` keeps the axis labels inside the grid box, so left/right/
 * top/bottom are the outer bound of everything the axes draw. Both charts share
 * one object so the two cards cannot drift apart.
 *
 * These numbers come from the ECharts 6.1.0 source and not from a browser run:
 * `frontend/node_modules` is not installed in this worktree, so the insets
 * still have to be confirmed on the real page.
 */
export const CHART_GRID = { left: 8, right: 51, top: 44, bottom: 58, containLabel: true };

/**
 * Shared zoom configuration for the cockpit charts.
 * The date axis and the money axis (left y) zoom together; the order-count axis
 * (right y, yAxisIndex 1) keeps its automatic scale because the two axes carry
 * different units. `filterMode: 'none'` is the documented ECharts 6 behaviour for
 * "clip out-of-window points instead of removing them from the series", which is
 * what should keep the money curve connected. That wording is a requirement and
 * not a measurement: it was never checked in a browser (this worktree has no
 * `frontend/node_modules`), so if the curve breaks or the right axis is filtered
 * as well, fall back to `weakFilter` and record the outcome in
 * `docs/design/bi-cockpit-zoom-and-roi-trend.md`.
 */
export function buildZoomOptions(): DataZoomComponentOption[] {
  return [
    { type: 'inside', xAxisIndex: 0 },
    { type: 'slider', xAxisIndex: 0 },
    { type: 'inside', yAxisIndex: 0, filterMode: 'none' },
    { type: 'slider', yAxisIndex: 0, orient: 'vertical', filterMode: 'none' },
  ];
}

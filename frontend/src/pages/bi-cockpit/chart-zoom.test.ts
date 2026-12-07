import { describe, expect, it } from 'vitest';
import { CHART_GRID } from './chart-zoom';

// ECharts 6.1.0 dataZoom slider defaults (component/dataZoom/SliderZoomView).
const BOTTOM_SLIDER_RESERVE = 30 /* track */ + 7 /* drag strip */ + 15 /* edge gap */;
const RIGHT_SLIDER_RESERVE = 30 /* track */ + 7 /* drag strip */ + 15 /* edge gap */;

describe('cockpit chart grid insets', () => {
  it('keeps the date labels clear of the bottom zoom slider', () => {
    expect(CHART_GRID.bottom).toBeGreaterThanOrEqual(BOTTOM_SLIDER_RESERVE);
  });

  it('keeps the right axis labels clear of the vertical zoom slider', () => {
    expect(CHART_GRID.right).toBeGreaterThanOrEqual(RIGHT_SLIDER_RESERVE);
  });
});

import { render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import { ForecastSources } from '../../shared/ForecastSources';

it('distinguishes incomplete advertising from zero and exposes coverage', () => {
  render(<ForecastSources value={{ basis: 'intraday', cutoff: '2026-12-15T05:00:00Z',
    ads: { latest: '2026-12-15T04:50:00Z', missing: 1, stale: 2 } }}
    quality={{ covered_count: 3, estimated_count: 1, missing_count: 0, total_count: 4, coverage_rate: '0.75' }} />);
  const status = screen.getByLabelText('预测与广告更新情况');
  expect(status).toHaveTextContent('广告最近采集 2026/12/15 11:50');
  expect(status).toHaveTextContent('1 家店今日尚无完整广告采集');
  expect(status).toHaveTextContent('2 家店广告采集已超过 90 分钟');
  expect(status).toHaveTextContent('覆盖 75.00%');
  expect(status).toHaveTextContent('补估 1 单');
});


it('identifies the provisional pool across midnight and warns about partial profits', () => {
  render(<ForecastSources value={{ basis: 'previous_intraday', cutoff: '2026-12-14T16:47:00Z' }}
    quality={{ covered_count: 6, estimated_count: 0, missing_count: 34, total_count: 40, coverage_rate: '0.15' }} />);
  const status = screen.getByLabelText('预测与广告更新情况');
  expect(status).toHaveTextContent('V15 昨日盘中（临时） 2026/12/14 23:47');
  expect(status).toHaveTextContent('昨日正式批次尚未生成');
  expect(status).toHaveTextContent('34 单未计入');
  expect(status).toHaveTextContent('广告费仍按完整范围扣除');
});

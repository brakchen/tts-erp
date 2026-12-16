import { act, render, screen } from '@testing-library/react';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, expect, it, vi } from 'vitest';
import { ForecastSources } from '../../shared/ForecastSources';

afterEach(() => { toastQueue.clear(); vi.useRealTimers(); });

function mount(value: unknown, quality?: Parameters<typeof ForecastSources>[0]['quality']) {
  return render(<><ForecastSources value={value} quality={quality} /><Toast.Provider /></>);
}

it('shows advertising and coverage facts together in one toast instead of inline content', async () => {
  mount({ basis: 'intraday', cutoff: '2026-12-15T05:00:00Z',
    ads: { latest: '2026-12-15T04:50:00Z', missing: 1, stale: 2 } },
    { covered_count: 3, estimated_count: 1, missing_count: 0, total_count: 4, coverage_rate: '0.75' });
  const title = await screen.findByText('预测与广告更新情况');
  const notice = title.closest('[data-slot="toast"]');
  expect(notice).toHaveTextContent('广告最近采集 2026/12/15 11:50');
  expect(notice).toHaveTextContent('1 家店今日尚无完整广告采集');
  expect(notice).toHaveTextContent('2 家店广告采集已超过 90 分钟');
  expect(notice).toHaveTextContent('覆盖 75.00%');
  expect(notice).toHaveTextContent('补估 1 单');
  expect(document.querySelector('section[aria-label="预测与广告更新情况"]')).toBeNull();
  expect(toastQueue.visibleToasts).toHaveLength(1);
});

it('includes provisional-pool and partial-profit details in the same toast', async () => {
  mount({ basis: 'previous_intraday', cutoff: '2026-12-14T16:47:00Z' },
    { covered_count: 6, estimated_count: 0, missing_count: 34, total_count: 40, coverage_rate: '0.15' });
  const title = await screen.findByText('预测与广告更新情况');
  const notice = title.closest('[data-slot="toast"]');
  expect(notice).toHaveTextContent('V15 昨日盘中（临时） 2026/12/14 23:47');
  expect(notice).toHaveTextContent('昨日正式批次尚未生成');
  expect(notice).toHaveTextContent('34 单未计入');
  expect(notice).toHaveTextContent('广告费仍按完整范围扣除');
  expect(toastQueue.visibleToasts).toHaveLength(1);
});

it('automatically closes the notification after ten seconds', async () => {
  vi.useFakeTimers();
  mount({ basis: 'intraday', cutoff: '2026-12-15T05:00:00Z' });
  await act(async () => {});
  expect(toastQueue.visibleToasts).toHaveLength(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(9_999); });
  expect(toastQueue.visibleToasts).toHaveLength(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(1); });
  expect(toastQueue.visibleToasts).toHaveLength(0);
});

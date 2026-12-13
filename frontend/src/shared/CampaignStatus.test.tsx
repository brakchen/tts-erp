import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { decodeCampaignStatus, type CampaignStatus } from './campaign-status';
import { CampaignStatusBadge, CampaignStatusTime } from './CampaignStatus';

const status: CampaignStatus = {
  code: 'active', label: '投放中', detail: null, isStale: false,
  observedAt: '2026-11-29T06:10:00Z', receivedAt: '2026-11-29T06:11:00Z',
  rawPrimaryStatus: 'delivery_ok', rawStatus: 'campaign_delivery_ok', rawOptStatus: '0',
};
afterEach(cleanup);

it('renders the source observation time rather than the upload or spend date', () => {
  render(<><CampaignStatusBadge status={status} /><CampaignStatusTime status={status} /></>);
  expect(screen.getByText('投放中')).toBeVisible();
  expect(document.querySelector('time')).toHaveAttribute('datetime', status.observedAt);
});

it('renders both the observation and tooltip in Vietnam time at the year boundary', () => {
  const observedAt = '2026-12-31T17:00:00Z';
  render(<CampaignStatusTime status={{ ...status, observedAt }} />);
  const time = screen.getByText('2027/01/01 00:00:00');
  expect(time).toHaveAttribute('datetime', observedAt);
  expect(time.title).toContain('越南时间（UTC+7）');
  expect(time.title).toContain('2027/01/01 00:00:00');
});

it('shows a server-marked stale state as the last observation without treating it as current delivery', () => {
  render(<CampaignStatusBadge status={{ ...status, isStale: true }} />);
  expect(screen.getByText('上次：投放中')).toBeVisible();
  expect(screen.getByText('状态更新滞后')).toBeVisible();
  expect(screen.queryByText('投放中', { exact: true })).not.toBeInTheDocument();
});

it('preserves unknown state labels and reasons without guessing a paused state', () => {
  const unknown = decodeCampaignStatus({ ...status, code: 'TEST_new_state', label: '未知状态', detail: 'TEST_unrecognized_reason' });
  render(<CampaignStatusBadge status={unknown} />);
  expect(screen.getByText('未知状态')).toBeVisible();
  expect(screen.getByText('TEST_unrecognized_reason')).toBeVisible();
  expect(screen.queryByText('已暂停')).not.toBeInTheDocument();
});

it('represents missing observations explicitly', () => {
  expect(decodeCampaignStatus(undefined)).toBeNull();
  render(<><CampaignStatusBadge status={null} /><CampaignStatusTime status={null} /></>);
  expect(screen.getByText('尚未同步')).toBeVisible();
  expect(document.querySelector('time')).toBeNull();
});

it.each([
  { isStale: 'false' }, { observedAt: 'not-a-date' }, { observedAt: '2026-11-29T06:10:00' },
  { receivedAt: null }, { label: 1 }, { rawStatus: [] },
])('rejects a malformed observation instead of misrepresenting its freshness: %j', (invalid) => {
  expect(() => decodeCampaignStatus({ ...status, ...invalid })).toThrow('数据格式不符合约定');
});

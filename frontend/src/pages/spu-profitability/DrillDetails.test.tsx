import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import DrillDetails from './DrillDetails';

const status = {
  code: 'paused', label: '已暂停', detail: null, isStale: false,
  observedAt: '2026-11-29T06:10:00Z', receivedAt: '2026-11-29T06:11:00Z',
  rawPrimaryStatus: 'disable', rawStatus: 'campaign_disable', rawOptStatus: '1',
};
const ad = { seller_id: 'TEST_SELLER', advertiser_id: 'TEST_ADV', campaign_id: 'TEST_CAMPAIGN', spend: '123.4500', orders: 0, first_day: '2026-09-01', last_day: '2026-09-30', campaignStatus: status };
async function showAds(ads: unknown[]) {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ ads, meta: {} }), { headers: { 'Content-Type': 'application/json' } })));
  render(<DrillDetails root="" row={{ spu_pk: '101', spu_id: 'TEST_SPU', title: 'TEST 商品', status: null, main_image_url: null }} meta={{}} enums={{}} start="2026-09-01" end="2026-09-30" cache={new Map()} fence={{ current: 0 }} onClose={() => {}} />);
  await userEvent.click(screen.getByRole('tab', { name: '广告', exact: true }));
}
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it('shows current status next to historical spend without losing account-specific observations', async () => {
  await showAds([ad, { ...ad, advertiser_id: 'TEST_SECOND_ADV', campaignStatus: { ...status, label: '未投放', code: 'not_delivering', detail: 'TEST_product_conflict', isStale: true } }]);
  const table = await screen.findByRole('grid', { name: '广告表格' });
  expect(within(table).getByText('已暂停')).toBeVisible();
  expect(within(table).getByText('上次：未投放')).toBeVisible();
  expect(within(table).getByText('TEST_product_conflict')).toBeVisible();
  expect(within(table).getAllByText('123.45')).toHaveLength(2);
  expect(table.querySelectorAll('time')).toHaveLength(2);
  expect(screen.getByText(/与所选消耗日期无关/)).toBeVisible();
});

it('keeps historical spend available when a campaign has not yet synced', async () => {
  await showAds([{ ...ad, campaignStatus: null }]);
  expect(await screen.findByText('尚未同步')).toBeVisible();
  expect(screen.getByText('123.45')).toBeVisible();
});

it('reports malformed status data instead of crashing while rendering the detail', async () => {
  await showAds([{ ...ad, campaignStatus: { ...status, observedAt: 'TEST_invalid' } }]);
  expect(await screen.findByRole('alert')).toHaveTextContent('数据格式不符合约定');
  expect(screen.queryByRole('grid', { name: '广告表格' })).not.toBeInTheDocument();
});

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SyncFreshness } from './sync-freshness';
import { stubVirtualTableSizes } from '../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

function json(data: unknown, status = 200, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(data), { status, headers });
}

function stubFetch(payload: unknown, status = 200) {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => String(input).endsWith('/v2/sync/freshness-overview')
    ? Promise.resolve(json(payload, status))
    : Promise.resolve(json({ detail: 'TEST_not_found' }, 404))));
}

const overview = {
  server_time: '2026-12-12T02:00:00+00:00',
  sources: [
    { key: 'ad_daily', label: '广告消耗', synced_at: '2026-12-12T02:00:00+00:00', severity: 'ok', last_status: 'ok', detail: 'plugin.ad_daily 最近写入（全店铺）' },
    { key: 'fx', label: '汇率', synced_at: null, severity: 'unknown', last_status: null, detail: null },
  ],
};

afterEach(() => vi.unstubAllGlobals());

describe('global header sync freshness', () => {
  it('keeps every source as chip, label and time without title or detail copy', async () => {
    stubFetch(overview);
    const { container } = render(<SyncFreshness root="/tts" />);

    await screen.findByText('广告消耗');
    expect(fetch).toHaveBeenCalledWith('/tts/v2/sync/freshness-overview', expect.anything());

    const daily = container.querySelector('[data-source="ad_daily"]') as HTMLElement;
    expect(daily.dataset.severity).toBe('ok');
    expect(within(daily).getByText('正常')).toHaveAttribute('data-color', 'success');
    const dailyTime = daily.querySelector('time');
    expect(dailyTime).toHaveAttribute('datetime', '2026-12-12T02:00:00+00:00');
    expect(dailyTime).toHaveAttribute('title', '2026/12/12 09:00:00 · 越南时间（UTC+7）');
    expect(dailyTime).toHaveTextContent('12/12 09:00');

    const fx = container.querySelector('[data-source="fx"]') as HTMLElement;
    expect(fx.dataset.severity).toBe('unknown');
    expect(within(fx).getByText('滞后')).toHaveAttribute('data-color', 'danger');
    const fxTime = fx.querySelector('time');
    expect(fxTime).toHaveTextContent('—');
    expect(fxTime).not.toHaveAttribute('datetime');

    expect(screen.queryByText('数据同步进度')).toBeNull();
    expect(screen.queryByText(/最近一次成功同步/)).toBeNull();
    expect(screen.queryByText(/最近写入/)).toBeNull();
  });

  it('maps ok to 正常 and every other severity to 滞后', async () => {
    stubFetch({
      server_time: '2026-12-12T02:00:00+00:00',
      sources: [
        { key: 'a', label: '广告消耗', synced_at: '2026-12-12T02:00:00+00:00', severity: 'ok', last_status: null, detail: null },
        { key: 'b', label: '订单', synced_at: null, severity: 'crit', last_status: 'failed', detail: null },
        { key: 'c', label: '汇率', synced_at: null, severity: 'unknown', last_status: null, detail: null },
      ],
    });
    const { container } = render(<SyncFreshness root="/tts" />);
    await screen.findByText('订单');
    expect(within(container.querySelector('[data-source="a"]') as HTMLElement).getByText('正常')).toHaveAttribute('data-color', 'success');
    expect(within(container.querySelector('[data-source="b"]') as HTMLElement).getByText('滞后')).toHaveAttribute('data-color', 'danger');
    expect(within(container.querySelector('[data-source="c"]') as HTMLElement).getByText('滞后')).toHaveAttribute('data-color', 'danger');
  });

  it('renders nothing while the read is in flight', async () => {
    let release!: () => void;
    const gate = new Promise<Response>((resolve) => { release = () => resolve(json(overview)); });
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => String(input).endsWith('/v2/sync/freshness-overview')
      ? gate
      : Promise.resolve(json({ detail: 'TEST_not_found' }, 404))));
    const { container } = render(<SyncFreshness root="/tts" />);

    expect(container.firstChild).toBeNull();
    await act(async () => { release(); });
    expect(await screen.findByText('广告消耗')).toBeVisible();
  });

  it('shows the failure copy when the endpoint fails', async () => {
    stubFetch({}, 500);
    render(<SyncFreshness root="/tts" />);
    expect(await screen.findByText('同步状态加载失败')).toBeVisible();
    expect(screen.queryByText('广告消耗')).toBeNull();
  });

  it('rejects malformed payloads with the failure copy', async () => {
    stubFetch({ server_time: '2026-12-12T02:00:00+00:00', sources: [
      { key: 'ad_daily', label: '广告消耗', synced_at: null, last_status: null, detail: null },
    ] });
    const first = render(<SyncFreshness root="/tts" />);
    expect(await screen.findByText('同步状态加载失败')).toBeVisible();
    first.unmount();

    stubFetch({ server_time: '2026-12-12T02:00:00+00:00', sources: [
      { key: 'ad_daily', label: '广告消耗', synced_at: 20261212, severity: 'ok', last_status: null, detail: null },
    ] });
    render(<SyncFreshness root="/tts" />);
    await waitFor(() => expect(screen.getByText('同步状态加载失败')).toBeVisible());
  });
});

it.each([['ad_daily', '广告消耗'], ['ad_status', '广告状态']])('shows shop freshness for %s', async (key, label) => {
  stubFetch({ ...overview, sources: [{ ...overview.sources[0], key, label, severity: 'warn',
    shop_summary: { healthy: 1, badge: '1 店异常', threshold_minutes: 90, shops: [
      { shop_id: 'TEST_a', name: 'TEST 甲店', synced_at: null, severity: 'unknown' },
      { shop_id: 'TEST_b', name: 'TEST 乙店', synced_at: overview.server_time, severity: 'ok' },
    ] },
  }] });
  render(<SyncFreshness root="/tts" />);
  const trigger = await screen.findByRole('button', { name: new RegExp(label) });
  expect(within(trigger).getByText('1 店异常')).toHaveAttribute('data-color', 'warning');
  fireEvent.mouseEnter(trigger);
  const panel = screen.getByRole('region', { name: label + '同步情况' });
  expect(panel).toHaveTextContent('1/2 正常');
  expect(panel).toHaveTextContent('TEST 甲店—暂无数据');
  expect(panel).toHaveTextContent('TEST 乙店12/12 09:00正常');
  expect(panel).toHaveTextContent('90 分钟');
  fireEvent.mouseLeave(panel);
  await waitFor(() => expect(panel).not.toBeInTheDocument());
  fireEvent.mouseEnter(trigger);
  fireEvent.keyDown(document, { key: 'Escape' });
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  fireEvent.click(trigger);
  expect(trigger).toHaveAttribute('aria-expanded', 'true');
  fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
});

it('virtualizes the shop list and unmounts rows outside the viewport', async () => {
  const shops = Array.from({ length: 60 }, (_, index) => ({
    shop_id: `TEST_${index}`, name: `TEST 店 ${index}`, synced_at: overview.server_time, severity: 'ok',
  }));
  stubFetch({ ...overview, sources: [{ ...overview.sources[0], key: 'ad_daily', label: '广告消耗', severity: 'ok',
    shop_summary: { healthy: 60, badge: '60 店正常', threshold_minutes: 90, shops },
  }] });
  render(<SyncFreshness root="/tts" />);
  const trigger = await screen.findByRole('button', { name: /广告消耗/ });
  fireEvent.mouseEnter(trigger);
  const grid = await screen.findByRole('grid', { name: '广告消耗店铺同步情况' });
  expect(grid).toHaveAttribute('aria-rowcount', '61');
  const renderedRows = within(grid).getAllByRole('row');
  expect(renderedRows.length).toBeGreaterThan(1);
  expect(renderedRows.length).toBeLessThan(60);
  expect(within(grid).getByRole('rowheader', { name: 'TEST 店 0' })).toBeVisible();
  expect(within(grid).queryByRole('rowheader', { name: 'TEST 店 59' })).toBeNull();
});

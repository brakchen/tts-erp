import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import BiCockpit from './index';

vi.mock('./CockpitTrend', () => ({ default: () => <div role="img" aria-label="趋势图占位" /> }));
vi.mock('./CockpitRoiTrend', () => ({
  default: ({ rows }: { rows: { date: string }[] }) =>
    rows.length === 0
      ? <p>当前范围暂无每日数据</p>
      : <div role="img" aria-label={`ROI 趋势图占位：${rows.map((row) => row.date).join('、')}`} />,
}));
vi.mock('./ShopComparison', () => ({
  default: ({ shops, onSelect }: { shops: { shop_pk: number; account_name: string | null }[]; onSelect: (shopPk: number) => void }) =>
    shops.length === 0
      ? <p>当前范围暂无店铺经营数据</p>
      : <div>{shops.map((shop) => <button key={shop.shop_pk} type="button" onClick={() => onSelect(shop.shop_pk)}>切换到 {shop.account_name}</button>)}</div>,
}));

const props: PageProps = { bootstrap: { rootPath: '/tts', pageId: 'bi-cockpit', releaseId: 'TEST', navigation: [] } };
// 页面自身不挂 Toast.Provider（由 AppShell 挂），测试渲染时补挂并在用例后清空队列。
const Cockpit = (properties: PageProps) => <><BiCockpit {...properties} /><Toast.Provider /></>;

const payload = {
  range: {
    start: '2026-11-01', end: '2026-11-30', days: 30, preset: 'custom',
    timezone: 'Asia/Ho_Chi_Minh', timezone_source: 'shop',
    previous_start: '2026-10-02', previous_end: '2026-10-31',
  },
  scope: { shop_pk: 1, shop_count: 1 },
  currency: { display: 'CNY', usd_cny: '6.7', vnd_cny: '3900', as_of: '2026-11-30T00:00:00+00:00' },
  totals: {
    gmv: '1000.0000', sales: '1100.0000', net_revenue: '900.0000', net_profit: '120.5000',
    ad_spend: '80.0000', roi_real: '1.5000', order_count: 12, refund_rate: '0.0200', spu_count: 1,
  },
  previous: { gmv: '800.0000', order_count: 10, ad_spend: '100.0000' },
  series: [
    { date: '2026-11-01', gmv: '100.0000', order_count: 1, ad_spend: '8.0000', net_profit: '20.0000', roi_real: '2.5000', roi_breakeven: '3.1000', ad_system_actual_roi: '2.0000', ad_system_breakeven_roi: null },
    { date: '2026-11-02', gmv: '200.0000', order_count: 2, ad_spend: '9.0000', net_profit: '15.0000', roi_real: '1.6667', roi_breakeven: '2.4000', ad_system_actual_roi: '1.5000', ad_system_breakeven_roi: '1.9000' },
  ],
  shops: [
    { shop_pk: 1, shop_id: 'TEST_SHOP', account_name: '测试店铺', shop_alias: null, region: 'VN', gmv: '1000.0000', order_count: 12, ad_spend: '80.0000' },
  ],
  top_spus: [
    { spu_pk: 9, spu_id: 'SPU-9', title: '测试商品', shop_pk: 1, shop_id: 'TEST_SHOP', shop_name: '测试店铺', net_profit: '120.5000', gmv: '500.0000', ad_spend: '20.0000', roi_real: '1.5000', refund_rate: '0.0100', order_count: 3 },
  ],
};

function json(data: unknown, status = 200, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(data), { status, headers });
}

function responses(url: string) {
  if (url.includes('/v2/commerce/channel-accounts')) return json([{ id: 1, shop_id: 'TEST_SHOP', account_name: '测试店铺', shop_alias: null, region: 'VN', platform: 'tiktok' }]);
  if (url.endsWith('/v2/reporting/coverage')) return json({ total_spus: 4299, missing_cost_spus: 12 });
  if (url.endsWith('/v2/sync/status')) return json({ server_time: '2026-12-01T00:00:00Z', jobs: [
    { job_name: 'TEST_job', severity: 'crit', last_status: 'failed' },
    { job_name: 'TEST_ok', severity: 'ok', last_status: 'succeeded' },
  ] });
  if (url.includes('/v2/bi/cockpit')) return json(payload);
  throw new Error(`Unexpected request ${url}`);
}

// The ROI card is required to sit directly below the daily trend card, so the
// assertion has to look at the DOM order and not only at the presence.
function commonContainer(a: HTMLElement, b: HTMLElement): HTMLElement {
  let node: HTMLElement | null = a;
  while (node && !node.contains(b)) {
    node = node.parentElement;
  }
  if (!node) throw new Error('the two chart cards are not in the same tree');
  return node;
}

function childIn(node: HTMLElement, container: HTMLElement): HTMLElement {
  let current: HTMLElement = node;
  while (current.parentElement && current.parentElement !== container) {
    current = current.parentElement;
  }
  return current;
}

afterEach(() => { toastQueue.clear(); vi.unstubAllGlobals(); });

describe('business cockpit page', () => {
  it('renders server totals, shop split, top SPU link and data quality without client finance math', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);

    const gmv = await screen.findByRole('region', { name: 'GMV' });
    expect(within(gmv).getByText('¥1,000.00')).toBeVisible();
    expect(within(screen.getByRole('region', { name: '净利' })).getByText('¥120.50')).toBeVisible();
    expect(within(screen.getByRole('region', { name: '真实 ROI' })).getByText('1.50')).toBeVisible();
    expect(within(screen.getByRole('region', { name: '订单数' })).getByText('12')).toBeVisible();
    expect(screen.queryByText('店铺对比')).toBeNull();
    expect(screen.getByText('12 / 4,299')).toBeVisible();

    const link = screen.getByRole('link', { name: '测试商品' });
    expect(link).toHaveAttribute('href', '/tts/v2/pages/spu-roi?shop_pk=1&spu_ids=SPU-9&w_start=&w_end=');
    expect(screen.getByRole('img', { name: '趋势图占位' })).toBeVisible();
    expect(screen.getByLabelText('开始日期')).toHaveValue('');
    expect(screen.getByLabelText('结束日期')).toHaveValue('');
  });

  it('requests the unrestricted range by default and shows an actionable error with retry', async () => {
    let calls = 0;
    const fetchMock = vi.fn(async (url: string) => {
      if (!url.includes('/v2/bi/cockpit')) return responses(url);
      calls += 1;
      return calls === 1 ? json({ detail: 'TEST upstream failure' }, 500) : json(payload);
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);

    expect(await screen.findByText('经营数据加载失败')).toBeVisible();
    expect(screen.getByText(/HTTP 500/)).toBeVisible();
    const cockpitCall = fetchMock.mock.calls.map(([url]) => String(url)).find((url) => url.includes('/v2/bi/cockpit'));
    expect(cockpitCall).toBeDefined();
    expect(cockpitCall).not.toContain('preset=');
    expect(cockpitCall).not.toContain('start_date=');

    await userEvent.click(screen.getByRole('button', { name: '重试' }));
    const gmv = await screen.findByRole('region', { name: 'GMV' });
    expect(within(gmv).getByText('¥1,000.00')).toBeVisible();
  });

  it('shows shop comparison only when more than one shop is in scope, and stages the picked shop until 查询', async () => {
    const twoShops = {
      ...payload,
      shops: [
        payload.shops[0],
        { ...payload.shops[0], shop_pk: 2, shop_id: 'TEST_SHOP_2', account_name: '第二店铺' },
      ],
    };
    const fetchMock = vi.fn(async (url: string) => (url.includes('/v2/bi/cockpit') ? json(twoShops) : responses(url)));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);

    expect(await screen.findByText('店铺对比')).toBeVisible();
    const cockpitReads = () => fetchMock.mock.calls.map(([url]) => String(url)).filter((url) => url.includes('/v2/bi/cockpit'));

    await userEvent.click(screen.getByRole('button', { name: '切换到 第二店铺' }));
    // 只改草稿，不发请求。
    expect(cockpitReads()).toHaveLength(1);

    await userEvent.click(screen.getByRole('button', { name: '查询' }));
    await waitFor(() => {
      expect(cockpitReads().some((url) => url.includes('shop_pk=2'))).toBe(true);
    });
    await waitFor(() => expect(screen.queryByText('店铺对比')).toBeNull());
  });

  it('applies an explicit start and end date only after 查询', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);
    await screen.findByRole('region', { name: 'GMV' });
    const cockpitReads = () => fetchMock.mock.calls.map(([url]) => String(url)).filter((url) => url.includes('/v2/bi/cockpit'));

    fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-11-05' } });
    fireEvent.change(screen.getByLabelText('结束日期'), { target: { value: '2026-11-10' } });
    // 修改日期不触发查询。
    expect(cockpitReads()).toHaveLength(1);

    await userEvent.click(screen.getByRole('button', { name: '查询' }));

    await waitFor(() => {
      expect(cockpitReads().some((url) => url.includes('start_date=2026-11-05') && url.includes('end_date=2026-11-10'))).toBe(true);
    });
    // 一次点击只发一次经营数据请求。
    expect(cockpitReads()).toHaveLength(2);
    expect(screen.getByRole('link', { name: '测试商品' })).toHaveAttribute(
      'href',
      '/tts/v2/pages/spu-roi?shop_pk=1&spu_ids=SPU-9&w_start=2026-11-05&w_end=2026-11-10',
    );
  });

  it('applies a half-open range with only a start date', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);
    await screen.findByRole('region', { name: 'GMV' });

    fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-11-05' } });
    await userEvent.click(screen.getByRole('button', { name: '查询' }));

    await waitFor(() => {
      const urls = fetchMock.mock.calls.map(([url]) => String(url));
      expect(urls.some((url) => url.includes('start_date=2026-11-05') && !url.includes('end_date='))).toBe(true);
    });
  });

  it('renders an unrestricted payload without previous-period comparisons', async () => {
    const unrestricted = {
      ...payload,
      range: { ...payload.range, start: null, end: null, days: 0, preset: 'all', previous_start: null, previous_end: null },
      previous: null,
      series: [],
    };
    const fetchMock = vi.fn(async (url: string) => (url.includes('/v2/bi/cockpit') ? json(unrestricted) : responses(url)));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);

    const gmv = await screen.findByRole('region', { name: 'GMV' });
    expect(within(gmv).getByText('¥1,000.00')).toBeVisible();
    expect(within(gmv).queryByText(/（展示值）/)).toBeNull();
    expect(screen.getAllByText(/不限/).length).toBeGreaterThan(0);
  });

  it('rejects a reversed date range before sending a request', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);
    await screen.findByRole('region', { name: 'GMV' });
    const before = fetchMock.mock.calls.length;

    fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-11-10' } });
    fireEvent.change(screen.getByLabelText('结束日期'), { target: { value: '2026-11-05' } });
    await userEvent.click(screen.getByRole('button', { name: '查询' }));

    // 校验提醒走 toast，字段只保留标红。
    expect(await screen.findByText('开始日期不能晚于结束日期')).toBeVisible();
    expect(screen.getByLabelText('开始日期')).toHaveAttribute('aria-invalid', 'true');
    expect(fetchMock.mock.calls.length).toBe(before);
  });

  it('shows a loading toast while the cockpit computes and closes it once data arrives', async () => {
    let finish!: () => void;
    const fetchMock = vi.fn((url: string) => {
      if (!url.includes('/v2/bi/cockpit')) return Promise.resolve(responses(url));
      return new Promise<Response>((resolve) => { finish = () => { resolve(json(payload)); }; });
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);

    await waitFor(() => expect(screen.getByText('正在加载经营数据')).toBeVisible());
    expect(screen.getByText('正在按当前筛选条件计算经营指标，请稍候…')).toBeVisible();
    // 页面内不再保留内联加载文案。
    expect(screen.queryByText('经营数据加载中…')).toBeNull();

    await act(async () => { finish(); });
    await screen.findByRole('region', { name: 'GMV' });
    await waitFor(() => expect(screen.queryByText('正在加载经营数据')).toBeNull());
  });

  it('renders the four ROI trend card from the payload series without extra requests', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);

    await screen.findByRole('region', { name: 'GMV' });
    expect(screen.getByText('四个 ROI 每日趋势')).toBeVisible();
    expect(screen.getByRole('img', { name: 'ROI 趋势图占位：2026-11-01、2026-11-02' })).toBeVisible();
    expect(screen.queryByText('当前范围暂无每日数据')).toBeNull();

    const urls = fetchMock.mock.calls.map(([url]) => String(url));
    expect(urls.filter((url) => url.includes('/v2/bi/cockpit'))).toHaveLength(1);
    expect(urls.every((url) => url.includes('/v2/bi/cockpit')
      || url.includes('/v2/commerce/channel-accounts')
      || url.includes('/v2/reporting/coverage')
      || url.includes('/v2/sync/status'))).toBe(true);
  });

  it('keeps the ROI trend card directly below the daily trend card', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);

    await screen.findByRole('region', { name: 'GMV' });
    const trend = screen.getByRole('heading', { name: '每日趋势' });
    const roi = screen.getByRole('heading', { name: '四个 ROI 每日趋势' });

    // Same container plus an immediate sibling: a swap or an inserted card fails.
    const container = commonContainer(trend, roi);
    const trendCard = childIn(trend, container);
    const roiCard = childIn(roi, container);
    expect(roiCard.previousElementSibling).toBe(trendCard);
  });

  it('shows the daily empty state when the range has no rows', async () => {
    const empty = { ...payload, series: [] };
    const fetchMock = vi.fn(async (url: string) => (url.includes('/v2/bi/cockpit') ? json(empty) : responses(url)));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);

    await screen.findByRole('region', { name: 'GMV' });
    expect(screen.getByText('当前范围暂无每日数据')).toBeVisible();
    expect(screen.queryByRole('img', { name: 'ROI 趋势图占位：2026-11-01、2026-11-02' })).toBeNull();
  });

  it('exposes a single 查询 action instead of separate apply and refresh buttons', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);
    await screen.findByRole('region', { name: 'GMV' });

    expect(screen.getAllByRole('button', { name: '查询' })).toHaveLength(1);
    expect(screen.queryByRole('button', { name: '应用' })).toBeNull();
    expect(screen.queryByRole('button', { name: '刷新' })).toBeNull();
  });

  it('re-queries the applied conditions when 查询 is clicked without changes', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);
    await screen.findByRole('region', { name: 'GMV' });
    const cockpitReads = () => fetchMock.mock.calls.map(([url]) => String(url)).filter((url) => url.includes('/v2/bi/cockpit'));
    expect(cockpitReads()).toHaveLength(1);

    await userEvent.click(screen.getByRole('button', { name: '查询' }));
    await waitFor(() => expect(cockpitReads()).toHaveLength(2));
    const latest = cockpitReads()[1];
    expect(latest).not.toContain('start_date=');
    expect(latest).not.toContain('shop_pk=');
  });
});

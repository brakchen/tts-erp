import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import { reportingDate } from '../../shared/reporting-time';
import BiCockpit from './index';
import { presetToRange } from './comparison';

// HeroUI 切换页签时会读取指示器动画，jsdom 尚未实现 Web Animations API。
const originalAnimations = Object.getOwnPropertyDescriptor(Element.prototype, 'getAnimations');
beforeAll(() => Object.defineProperty(Element.prototype, 'getAnimations', { configurable: true, value: () => [] }));
afterAll(() => {
  if (originalAnimations) Object.defineProperty(Element.prototype, 'getAnimations', originalAnimations);
  else Reflect.deleteProperty(Element.prototype, 'getAnimations');
});

vi.mock('./CockpitTrend', () => ({ default: () => <div role="img" aria-label="趋势图占位" /> }));
vi.mock('./CockpitRoiTrend', () => ({
  default: ({ rows }: { rows: { date: string }[] }) =>
    rows.length === 0
      ? <p>当前范围暂无每日数据</p>
      : <div role="img" aria-label={`ROI 趋势图占位：${rows.map((row) => row.date).join('、')}`} />,
}));

const props: PageProps = { bootstrap: { rootPath: '/tts', pageId: 'bi-cockpit', releaseId: 'TEST', navigation: [] } };
// 页面自身不挂 Toast.Provider（由 AppShell 挂），测试渲染时补挂并在用例后清空队列。
const Cockpit = (properties: PageProps) => <><BiCockpit {...properties} /><Toast.Provider /></>;

const payload = {
  empty: false, comparison: { rows: [], defaultPurchaseUnitCost: '40' }, historyAt: '2026-12-15T00:00:00Z',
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
    { shop_pk: 1, shop_id: 'TEST_SHOP', account_name: 'TEST_店铺', shop_alias: null, region: 'VN', gmv: '1000.0000', order_count: 12, ad_spend: '80.0000' },
  ],
  top_spus: [
    { spu_pk: 9, spu_id: 'SPU-9', title: '测试商品', shop_pk: 1, shop_id: 'TEST_SHOP', shop_name: 'TEST_店铺', net_profit: '120.5000', gmv: '500.0000', ad_spend: '20.0000', roi_real: '1.5000', refund_rate: '0.0100', order_count: 3 },
  ],
};

function json(data: unknown, status = 200, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(data), { status, headers });
}

function responses(url: string) {
  if (url.includes('/v2/bi/roi-daily')) return json(payload);
  if (url.includes('/v2/commerce/channel-accounts')) return json([{ id: 1, shop_id: 'TEST_SHOP', account_name: 'TEST_店铺', shop_alias: null, region: 'VN', platform: 'tiktok' }]);
  if (url.includes('/v2/bi/business')) return json(payload);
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

afterEach(() => { toastQueue.clear(); vi.unstubAllGlobals(); vi.useRealTimers(); });

describe('business cockpit page', () => {
  it('renders the trend cards without redundant explanatory copy', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);

    await screen.findByRole('img', { name: '趋势图占位' });
    expect(screen.queryByText(/虚线为预测净利/)).toBeNull();
    expect(screen.queryByText(/历史数据更新于/)).toBeNull();
    expect(screen.queryByText(/点击图例可隐藏/)).toBeNull();
    expect(screen.queryByText(/滚轮或拖动滑块/)).toBeNull();
    expect(screen.queryByText(/2026-11-01 — 2026-11-30 · 越南时间/)).toBeNull();
    expect(screen.queryByText('店铺对比')).toBeNull();
    expect(screen.queryByText('净利前 10 SPU')).toBeNull();
    expect(screen.queryByRole('link', { name: '测试商品' })).toBeNull();
    expect(screen.queryByRole('heading', { name: '数据质量' })).not.toBeInTheDocument();
    // 同步进度已上移到全局 header，页面内不再渲染该卡片。
    expect(screen.queryByRole('region', { name: '数据同步进度' })).toBeNull();
    expect(screen.getByRole('heading', { name: '店铺经营对比', level: 2 })).toBeVisible();
    expect(screen.queryByText('BUSINESS COCKPIT')).not.toBeInTheDocument();
    expect(screen.queryByText(/金额与口径由服务端计算/)).not.toBeInTheDocument();

    // 默认「最近 7 日」：自选输入回填换算后的生效区间。
    const week = presetToRange('week');
    expect(screen.getByLabelText('开始日期')).toHaveValue(week?.start);
    expect(screen.getByLabelText('结束日期')).toHaveValue(week?.end);
  });

  it('requests the default 最近 7 日 range and shows an actionable error with retry', async () => {
    let calls = 0;
    const fetchMock = vi.fn(async (url: string) => {
      if (!url.includes('/v2/bi/business')) return responses(url);
      calls += 1;
      return calls === 1 ? json({ detail: 'TEST upstream failure' }, 500) : json(payload);
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);

    expect(await screen.findByText('经营数据加载失败')).toBeVisible();
    expect(screen.getByText(/HTTP 500/)).toBeVisible();
    const cockpitCall = fetchMock.mock.calls.map(([url]) => String(url)).find((url) => url.includes('/v2/bi/business'));
    expect(cockpitCall).toBeDefined();
    expect(cockpitCall).not.toContain('profit_basis=');
    expect(cockpitCall).not.toContain('preset=');
    // 默认周期是「最近 7 日」：换算成越南日历下的绝对日期传给 cockpit。
    const week = presetToRange('week');
    expect(cockpitCall).toContain(`start_date=${week?.start}`);
    expect(cockpitCall).toContain(`end_date=${week?.end}`);
    const comparisonCall = fetchMock.mock.calls.map(([url]) => String(url)).find((url) => url.includes('/v2/bi/roi-daily'));
    expect(comparisonCall).toContain('start_date=');

    await userEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(await screen.findByRole('img', { name: '趋势图占位' })).toBeVisible();
  });

  it('keeps the removed shop comparison and top SPU cards out of the page with several shops in scope', async () => {
    const twoShops = {
      ...payload,
      shops: [
        payload.shops[0],
        { ...payload.shops[0], shop_pk: 2, shop_id: 'TEST_SHOP_2', account_name: 'TEST_第二店铺' },
      ],
    };
    const fetchMock = vi.fn(async (url: string) => (url.includes('/v2/bi/business') ? json(twoShops) : responses(url)));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);

    await screen.findByRole('img', { name: '趋势图占位' });
    expect(screen.queryByText('店铺对比')).toBeNull();
    expect(screen.queryByText('净利前 10 SPU')).toBeNull();
    expect(screen.queryByRole('button', { name: '切换到 TEST_第二店铺' })).toBeNull();
  });

  it('applies an explicit start and end date only after 查询', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);
    await screen.findByRole('img', { name: '趋势图占位' });
    const cockpitReads = () => fetchMock.mock.calls.map(([url]) => String(url)).filter((url) => url.includes('/v2/bi/business'));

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
    // 同一组条件同时驱动店铺对比：对比请求也换成自选区间。
    const comparisonReads = () => fetchMock.mock.calls.map(([url]) => String(url)).filter((url) => url.includes('/v2/bi/roi-daily'));
    const latestComparison = comparisonReads().at(-1) ?? '';
    expect(latestComparison).toContain('start_date=2026-11-05');
    expect(latestComparison).toContain('end_date=2026-11-10');
    expect(latestComparison).not.toContain('period=');
    // 自选生效时预设全部不高亮。
    expect(screen.getByRole('button', { name: '最近 7 日' })).toHaveAttribute('aria-pressed', 'false');
  });

  it('rejects a half-open range with only a start date before sending a request', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);
    await screen.findByRole('img', { name: '趋势图占位' });
    const before = fetchMock.mock.calls.length;

    // 默认区间已回填，先清空结束日期制造只填一端的输入。
    fireEvent.change(screen.getByLabelText('结束日期'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-11-05' } });
    await userEvent.click(screen.getByRole('button', { name: '查询' }));
    expect(await screen.findByText('请选择开始日期和结束日期')).toBeVisible();
    expect(screen.getByLabelText('开始日期')).toHaveValue('2026-11-05');
    expect(fetchMock.mock.calls.length).toBe(before);
  });

  it('renders an unrestricted payload without range copy', async () => {
    const unrestricted = {
      ...payload,
      range: { ...payload.range, start: null, end: null, days: 0, preset: 'all', previous_start: null, previous_end: null },
      previous: null,
      series: [],
    };
    const fetchMock = vi.fn(async (url: string) => (url.includes('/v2/bi/business') ? json(unrestricted) : responses(url)));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);

    await screen.findByRole('img', { name: '趋势图占位' });
    expect(screen.queryByText(/不限/)).toBeNull();
  });

  it('rejects a reversed date range before sending a request', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);
    await screen.findByRole('img', { name: '趋势图占位' });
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
      if (!url.includes('/v2/bi/business')) return Promise.resolve(responses(url));
      return new Promise<Response>((resolve) => { finish = () => { resolve(json(payload)); }; });
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);

    await waitFor(() => expect(screen.getByText('正在加载经营数据')).toBeVisible());
    expect(screen.getByText('正在按当前筛选条件计算经营指标，请稍候…')).toBeVisible();
    expect(document.querySelector('[data-cockpit-skeleton]')).toBeVisible();
    expect(document.querySelector('[data-cockpit-skeleton]')?.parentElement).toHaveAttribute('aria-busy', 'true');
    expect(screen.queryByRole('img', { name: '趋势图占位' })).toBeNull();
    // 页面内不再保留内联加载文案。
    expect(screen.queryByText('经营数据加载中…')).toBeNull();

    await act(async () => { finish(); });
    await screen.findByRole('img', { name: '趋势图占位' });
    expect(document.querySelector('[data-cockpit-skeleton]')).toBeNull();
    await waitFor(() => expect(screen.queryByText('正在加载经营数据')).toBeNull());
  });

  it('replaces both charts with skeletons during a new query, then stops on failure', async () => {
    let finish!: () => void;
    let calls = 0;
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (!url.includes('/v2/bi/business') || ++calls === 1) return Promise.resolve(responses(url));
      return new Promise<Response>(resolve => { finish = () => resolve(json({}, 500)); });
    }));
    render(<Cockpit {...props} />);
    await screen.findByRole('img', { name: '趋势图占位' });
    await userEvent.click(screen.getByRole('button', { name: '查询' }));
    expect(document.querySelector('[data-cockpit-skeleton]')).toBeVisible();
    expect(screen.queryByRole('img', { name: '趋势图占位' })).toBeNull();
    expect(await screen.findByRole('img', { name: /ROI 趋势图占位/ })).toBeVisible();
    await act(async () => { finish(); });
    expect(await screen.findByText('经营数据加载失败')).toBeVisible();
    expect(document.querySelector('[data-cockpit-skeleton]')).toBeNull();
    expect(screen.getByRole('button', { name: '重试' })).toBeEnabled();
  });

  it('renders the four ROI trend card from the payload series without extra requests', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);

    await screen.findByRole('img', { name: '趋势图占位' });
    expect(screen.getByText('四个 ROI 每日趋势')).toBeVisible();
    expect(screen.getByRole('img', { name: 'ROI 趋势图占位：2026-11-01、2026-11-02' })).toBeVisible();
    expect(screen.queryByText('当前范围暂无每日数据')).toBeNull();

    const urls = fetchMock.mock.calls.map(([url]) => String(url));
    expect(urls.filter((url) => url.includes('/v2/bi/business'))).toHaveLength(1);
    expect(urls.every((url) => url.includes('/v2/bi/business')
      || url.includes('/v2/bi/roi-daily')
      || url.includes('/v2/commerce/channel-accounts'))).toBe(true);
  });

  it('keeps the ROI trend card directly below the daily trend card', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);

    await screen.findByRole('img', { name: '趋势图占位' });
    const trend = screen.getByRole('heading', { name: '每日趋势' });
    const roi = screen.getByRole('heading', { name: '四个 ROI 每日趋势' });

    // Same container plus an immediate sibling: a swap or an inserted card fails.
    const container = commonContainer(trend, roi);
    const trendCard = childIn(trend, container);
    const roiCard = childIn(roi, container);
    expect(roiCard.previousElementSibling).toBe(trendCard);
  });

  it('shows the daily empty state when the range has no rows', async () => {
    const empty = { ...payload, empty: true, series: [] };
    const fetchMock = vi.fn(async (url: string) => (url.includes('/v2/bi/') ? json(empty) : responses(url)));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);

    await screen.findByRole('img', { name: '趋势图占位' });
    expect(screen.getByText('当前范围暂无每日数据')).toBeVisible();
    expect(screen.queryByRole('img', { name: /ROI 趋势图占位/ })).toBeNull();
  });

  it('retries ROI alone while retaining business results', async () => {
    let reads = 0;
    const fetchMock = vi.fn(async (url: string) =>
      url.includes('/roi-daily') && ++reads === 1 ? json({}, 500) : responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);
    await screen.findByRole('img', { name: '趋势图占位' });
    await screen.findByRole('button', { name: '重试 ROI' });
    act(() => { toastQueue.clear(); });
    await userEvent.click(screen.getByRole('button', { name: '刷新 ROI' }));
    expect(await screen.findByRole('img', { name: /ROI 趋势图占位/ })).toBeVisible();
    expect(fetchMock.mock.calls.filter(([url]) => url.includes('/business'))).toHaveLength(1);
  });

  it('exposes a single 查询 action instead of separate apply and refresh buttons', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);
    await screen.findByRole('img', { name: '趋势图占位' });

    expect(screen.getAllByRole('button', { name: '查询' })).toHaveLength(1);
    expect(screen.queryByRole('button', { name: '应用' })).toBeNull();
    expect(screen.queryByRole('button', { name: '刷新' })).toBeNull();
  });

  it('re-queries the applied conditions when 查询 is clicked without changes', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);
    await screen.findByRole('img', { name: '趋势图占位' });
    const reads = (path: string) => fetchMock.mock.calls.map(([url]) => String(url)).filter((url) => url.includes(path));
    expect(reads('/v2/bi/business')).toHaveLength(1);
    expect(reads('/v2/bi/roi-daily')).toHaveLength(1);

    await userEvent.click(screen.getByRole('button', { name: '查询' }));
    await waitFor(() => expect(reads('/v2/bi/business')).toHaveLength(2));
    await waitFor(() => expect(reads('/v2/bi/roi-daily')).toHaveLength(2));
    // 默认「最近 7 日」：重查仍带同一组换算日期，不带店铺过滤。
    const week = presetToRange('week');
    const latest = reads('/v2/bi/business')[1];
    expect(latest).toContain(`start_date=${week?.start}`);
    expect(latest).toContain(`end_date=${week?.end}`);
    expect(latest).not.toContain('shop_pk=');
    expect(reads('/v2/bi/roi-daily')[1]).toContain('start_date=');
  });

  it('uses one Vietnam day for both requests when 今天 is clicked, even after midnight', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-12-31T16:59:59Z'));
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);
    await screen.findByRole('img', { name: '趋势图占位' });
    const buttons = within(screen.getByRole('group', { name: '对比周期' })).getAllByRole('button');
    expect(buttons[0]).toHaveAccessibleName('今天');
    expect(buttons[1]).toHaveAccessibleName('昨天');
    const reads = (path: string) => fetchMock.mock.calls.map(([url]) => String(url)).filter(url => url.includes(path));
    const requestParams = (path: string) => {
      const request = reads(path).at(-1);
      return new URL(request ?? '', location.origin).searchParams;
    };
    const checkDay = async (day: string) => {
      const business = reads('/v2/bi/business').length;
      const roi = reads('/v2/bi/roi-daily').length;
      await userEvent.click(buttons[0]);
      await waitFor(() => {
        expect(reads('/v2/bi/business')).toHaveLength(business + 1);
        expect(reads('/v2/bi/roi-daily')).toHaveLength(roi + 1);
      });
      expect(buttons[0]).toHaveAttribute('aria-pressed', 'true');
      expect(screen.getByLabelText('开始日期')).toHaveValue(day);
      expect(screen.getByLabelText('结束日期')).toHaveValue(day);
      for (const path of ['/v2/bi/business', '/v2/bi/roi-daily']) {
        const params = requestParams(path);
        expect(params.get('start_date')).toBe(day);
        expect(params.get('end_date')).toBe(day);
        expect(params.has('through_yesterday')).toBe(false);
      }
      // 重复点击同一个快捷周期仍重新读取两个接口。
      const businessAfter = reads('/v2/bi/business').length;
      const roiAfter = reads('/v2/bi/roi-daily').length;
      await userEvent.click(buttons[0]);
      await waitFor(() => {
        expect(reads('/v2/bi/business')).toHaveLength(businessAfter + 1);
        expect(reads('/v2/bi/roi-daily')).toHaveLength(roiAfter + 1);
      });
      for (const path of ['/v2/bi/business', '/v2/bi/roi-daily']) {
        const params = requestParams(path);
        expect(params.get('start_date')).toBe(day);
        expect(params.get('end_date')).toBe(day);
      }
    };
    await checkDay('2026-12-31');
    vi.setSystemTime(new Date('2026-12-31T17:00:00Z'));
    await checkDay('2027-01-01');
  });

  it('applies preset buttons immediately to both sections without waiting for 查询', async () => {
    const fetchMock = vi.fn(async (url: string) => responses(url));
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);
    await screen.findByRole('img', { name: '趋势图占位' });
    const reads = (path: string) => fetchMock.mock.calls.map(([url]) => String(url)).filter(url => url.includes(path));
    const clickPreset = async (name: string) => {
      const business = reads('/v2/bi/business').length;
      const roi = reads('/v2/bi/roi-daily').length;
      await userEvent.click(screen.getByRole('button', { name }));
      await waitFor(() => {
        expect(reads('/v2/bi/business')).toHaveLength(business + 1);
        expect(reads('/v2/bi/roi-daily')).toHaveLength(roi + 1);
      });
    };

    fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-11-05' } });
    fireEvent.change(screen.getByLabelText('结束日期'), { target: { value: '2026-11-10' } });
    await userEvent.click(screen.getByRole('button', { name: '查询' }));
    await waitFor(() => expect(reads('/v2/bi/business').at(-1)).toContain('start_date=2026-11-05'));
    expect(reads('/v2/bi/business').filter(url => url.includes('start_date=2026-11-05'))
      .every(url => !url.includes('through_yesterday'))).toBe(true);

    await clickPreset('全部时间');
    expect(screen.getByRole('button', { name: '全部时间' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: '最近 7 日' })).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByLabelText('开始日期')).toHaveValue('');
    expect(screen.getByLabelText('结束日期')).toHaveValue('');
    expect(reads('/v2/bi/business').at(-1)).not.toContain('start_date=');
    expect(reads('/v2/bi/business').at(-1)).not.toContain('end_date=');
    expect(reads('/v2/bi/roi-daily').at(-1)).not.toContain('start_date=');
    expect(reads('/v2/bi/roi-daily').at(-1)).not.toContain('through_yesterday');

    await clickPreset('最近一个月');
    const month = presetToRange('month');
    expect(screen.getByLabelText('开始日期')).toHaveValue(month?.start);
    expect(screen.getByLabelText('结束日期')).toHaveValue(month?.end);
    for (const path of ['/v2/bi/business', '/v2/bi/roi-daily']) {
      expect(reads(path).at(-1)).toContain(`start_date=${month?.start}`);
      expect(reads(path).at(-1)).toContain(`end_date=${month?.end}`);
    }
    expect(screen.getByRole('button', { name: '最近一个月' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('applies a preset only to its date while keeping the applied shop and the uncommitted shop draft', async () => {
    const fetchMock = vi.fn(async (url: string) => {
      if (url.includes('/v2/commerce/channel-accounts')) {
        return json([
          { id: 1, shop_id: 'TEST_SHOP', account_name: 'TEST_店铺', shop_alias: null, region: 'VN', platform: 'tiktok' },
          { id: 2, shop_id: 'TEST_SHOP_2', account_name: 'TEST_第二店铺', shop_alias: null, region: 'VN', platform: 'tiktok' },
        ]);
      }
      return responses(url);
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);
    await screen.findByRole('img', { name: '趋势图占位' });
    const reads = (path: string) => fetchMock.mock.calls.map(([url]) => String(url)).filter(url => url.includes(path));

    await userEvent.click(screen.getByRole('button', { name: /店铺/ }));
    await userEvent.click(screen.getByRole('option', { name: /TEST_店铺/ }));
    expect(reads('/v2/bi/business').every(url => !url.includes('shop_pk='))).toBe(true);
    await userEvent.click(screen.getByRole('button', { name: '查询' }));
    await waitFor(() => expect(reads('/v2/bi/business').at(-1)).toContain('shop_pk=1'));

    // 只改店铺草稿，不点查询提交。
    await userEvent.click(screen.getByRole('button', { name: /店铺/ }));
    await userEvent.click(screen.getByRole('option', { name: /TEST_第二店铺/ }));
    const yesterday = presetToRange('yesterday');
    const business = reads('/v2/bi/business').length;
    const roi = reads('/v2/bi/roi-daily').length;
    await userEvent.click(screen.getByRole('button', { name: '昨天' }));
    await waitFor(() => {
      expect(reads('/v2/bi/business')).toHaveLength(business + 1);
      expect(reads('/v2/bi/roi-daily')).toHaveLength(roi + 1);
    });
    for (const path of ['/v2/bi/business', '/v2/bi/roi-daily']) {
      const latest = reads(path).at(-1) ?? '';
      expect(latest).toContain(`start_date=${yesterday?.start}`);
      expect(latest).toContain(`end_date=${yesterday?.end}`);
      expect(latest).toContain('shop_pk=1');
      expect(latest).not.toContain('shop_pk=2');
    }

    // 未提交的店铺草稿仍保留，点「查询」才应用。
    const beforeBusiness = reads('/v2/bi/business').length;
    await userEvent.click(screen.getByRole('button', { name: '查询' }));
    await waitFor(() => expect(reads('/v2/bi/business')).toHaveLength(beforeBusiness + 1));
    expect(reads('/v2/bi/business').at(-1)).toContain('shop_pk=2');
  });

  it('applies the shop filter to the cockpit request and the comparison rows', async () => {
    const values = { gmv: '100', orders: '5', adRoi: '3', breakeven: null, ads: '10', procurement: '40', cost: '50', profit: '-5', forecast: null };
    const row = { current: values, defaultPriceLines: 0, missingSales: 0, unlinkedLines: 0, missingLossQuantities: 0, days: [] };
    const fetchMock = vi.fn(async (url: string) => {
      if (url.includes('/v2/bi/business')) return json({ ...payload, comparison: { defaultPurchaseUnitCost: '40', rows: [
        { ...row, name: '全部店铺', shopPk: null },
        { ...row, name: 'TEST_店铺', shopPk: 1 },
        { ...row, name: 'TEST_第二店铺', shopPk: 2 },
      ] } });
      return responses(url);
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<Cockpit {...props} />);
    await screen.findByRole('img', { name: '趋势图占位' });
    await screen.findByRole('rowheader', { name: 'TEST_第二店铺' });

    await userEvent.click(screen.getByRole('button', { name: /店铺/ }));
    await userEvent.click(screen.getByRole('option', { name: /TEST_店铺/ }));
    // 改店铺只动草稿，点「查询」才提交。
    expect(fetchMock.mock.calls.map(([url]) => String(url)).every((url) => !url.includes('shop_pk='))).toBe(true);
    await userEvent.click(screen.getByRole('button', { name: '查询' }));

    await waitFor(() => {
      const cockpitCalls = fetchMock.mock.calls.map(([url]) => String(url)).filter((url) => url.includes('/v2/bi/business'));
      expect(cockpitCalls.at(-1)).toContain('shop_pk=1');
    });
    // 对比表只保留总计行与选中店铺行。
    expect(screen.getByRole('rowheader', { name: '全部店铺' })).toBeVisible();
    expect(screen.getByRole('rowheader', { name: 'TEST_店铺' })).toBeVisible();
    expect(screen.queryByRole('rowheader', { name: 'TEST_第二店铺' })).toBeNull();
  });
});

it('loads the independent Vietnam-close forecast tab on demand and preserves the overview filters', async () => {
  const fetchMock = vi.fn(async (url: string) => url.includes('/v2/bi/outstanding-profit')
    ? json({ asOfDate: '2026-12-11', knownAt: '2026-12-12T02:00:00Z', currency: 'CNY', timeZone: 'Asia/Ho_Chi_Minh',
      run: null, runs: [], totals: null, rows: [] })
    : responses(url));
  vi.stubGlobal('fetch', fetchMock);
  render(<Cockpit {...props} />);
  await screen.findByRole('img', { name: '趋势图占位' });
  expect(fetchMock.mock.calls.some(([url]) => url.includes('/outstanding-profit'))).toBe(false);
  fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-11-04' } });
  await userEvent.click(screen.getByRole('tab', { name: '未结清利润' }));
  expect(await screen.findByText(/暂无正式预测/)).toBeVisible();
  expect(screen.queryByRole('img', { name: '趋势图占位' })).toBeNull();
  await userEvent.click(screen.getByRole('tab', { name: '经营概览' }));
  expect(screen.getByLabelText('开始日期')).toHaveValue('2026-11-04');
  expect(screen.getByRole('img', { name: '趋势图占位' })).toBeVisible();
});

it('queries outstanding-profit date shortcuts immediately', async () => {
  const fetchMock = vi.fn(async (url: string) => {
    if (!url.includes('/v2/bi/outstanding-profit')) return responses(url);
    const day = new URL(url, location.origin).searchParams.get('as_of_date') ?? '2026-12-11';
    return json({ asOfDate: day, knownAt: '2026-12-12T02:00:00Z', currency: 'CNY', timeZone: 'Asia/Ho_Chi_Minh',
      run: null, runs: [], totals: null, rows: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  render(<Cockpit {...props} />);
  await userEvent.click(screen.getByRole('tab', { name: '未结清利润' }));
  expect(await screen.findByText(/暂无正式预测/)).toBeVisible();
  const reads = () => fetchMock.mock.calls.map(([url]) => String(url)).filter(url => url.includes('/outstanding-profit'));
  let count = reads().length;
  const today = reportingDate(new Date());
  await userEvent.click(screen.getByRole('button', { name: '今日动态预测' }));
  await waitFor(() => expect(reads()).toHaveLength(count + 1));
  expect(reads().at(-1)).toContain(`as_of_date=${today}`);
  expect(screen.getByLabelText('越南收盘日期')).toHaveValue(today);
  expect(await screen.findByText(new RegExp(`${today}.*暂无.*预测`))).toBeVisible();
  // 重复点击仍重新读取。
  count = reads().length;
  await userEvent.click(screen.getByRole('button', { name: '今日动态预测' }));
  await waitFor(() => expect(reads()).toHaveLength(count + 1));
  expect(reads().at(-1)).toContain(`as_of_date=${today}`);
  count = reads().length;
  await userEvent.click(screen.getByRole('button', { name: '昨日收盘' }));
  await waitFor(() => expect(reads()).toHaveLength(count + 1));
  expect(reads().at(-1)).not.toContain('as_of_date=');
  expect(await screen.findByText(/暂无正式预测/)).toBeVisible();
});

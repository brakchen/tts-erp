import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import InterceptMonitor from './index';
import type { PageCapabilities } from '../../shared/contracts';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

vi.mock('uplot-react', () => ({ default: ({ data }: { data: number[][] }) => <div data-testid="TEST_plot_data">{JSON.stringify(data)}</div> }));
const capabilities: PageCapabilities = { runtimeConfigs: false, interceptConfigs: false, interceptStats: true, interceptRequests: true };
const bootstrap = { rootPath: '/tts', pageId: 'intercept-stats', navigation: [], releaseId: 'TEST', pageCapabilities: capabilities };
const stats = { total_requests: 1537, whitelisted_requests: 1001, today_requests: 11, error_requests: 7,
  by_host: [{ label: 'TEST_<script>.example', count: 1537, percentage: '99.7' }],
  by_method: [{ label: 'GET', count: 1537, percentage: '88.8' }], by_status: [{ label: '未知', count: 1537, percentage: '77.7' }],
  daily: [{ date: '2026-10-23', count: 12 }, { date: '2026-10-24', count: 0 }] };
const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
const rows = { requests: [], total: 201, limit: 100, offset: 0 };
function api() {
  const fetcher = vi.fn(async (url: string, _init?: RequestInit) => json(url.includes('/stats?') ? stats : rows)); vi.stubGlobal('fetch', fetcher); return fetcher;
}
function mount(pageCapabilities: PageCapabilities | undefined = capabilities) { return render(<><InterceptMonitor bootstrap={{ ...bootstrap, pageCapabilities }} /><Toast.Provider /></>); }
beforeEach(() => window.history.replaceState(null, '', '/tts/v2/pages/intercept-stats'));
afterEach(() => { toastQueue.clear(); vi.unstubAllGlobals(); vi.useRealTimers(); window.history.replaceState(null, '', '/'); });

describe('combined interception monitoring', () => {
  it('虚拟化只渲染可视窗口内的行并给出总行数', async () => {
    const days = Array.from({ length: 200 }, (_, index) => ({ date: new Date(Date.UTC(2026, 0, 1 + index)).toISOString().slice(0, 10), count: index }));
    vi.stubGlobal('fetch', vi.fn(async (url: string) => json(url.includes('/stats?') ? { ...stats, daily: days } : rows)));
    const user = userEvent.setup({ delay: null }); mount();
    await within(screen.getByRole('region', { name: '总请求数' })).findByText('1,537');
    await user.click(screen.getByText('每日明细与分布'));
    const daily = await screen.findByRole('grid', { name: '每日请求（UTC）' });
    expect(daily).toHaveAttribute('aria-rowcount', '201');
    expect(within(daily).getAllByRole('row').length).toBeLessThan(100);
    expect(await within(daily).findByText(days[0].date)).toBeVisible();
    expect(within(daily).queryByText(days[199].date)).toBeNull();
  });
  it('shows backend values, UTC scope, safe labels and collapsible distributions', async () => {
    const fetcher = api(); const user = userEvent.setup({ delay: null }); mount();
    expect(await within(screen.getByRole('region', { name: '总请求数' })).findByText('1,537')).toBeVisible(); expect(screen.getByLabelText('今日请求（UTC）')).toHaveTextContent('11');
    await user.click(screen.getByText('每日明细与分布')); expect(await screen.findByText('99.7%')).toBeVisible(); expect(screen.getByText('88.8%')).toBeVisible(); expect(screen.getByText('77.7%')).toBeVisible();
    expect(screen.getByText('TEST_<script>.example')).toBeVisible(); expect(document.querySelector('script')).toBeNull();
    expect(fetcher).toHaveBeenCalledTimes(2); expect(fetcher.mock.calls.every(([, init]) => (init?.method ?? 'GET') === 'GET')).toBe(true);
  });
  it('uses identical filters for aggregates and records; paging only refreshes records', async () => {
    const fetcher = api(); const user = userEvent.setup({ delay: null }); mount(); await within(screen.getByRole('region', { name: '总请求数' })).findByText('1,537');
    await user.click(screen.getByRole('button', { name: '下一页' })); await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(3));
    expect(fetcher.mock.calls.filter(([url]) => url.includes('/stats?'))).toHaveLength(1);
    fireEvent.change(screen.getByLabelText('域名（精确）'), { target: { value: ' TEST.example ' } }); fireEvent.change(screen.getByLabelText('路径（包含）'), { target: { value: '/orders' } });
    fireEvent.change(screen.getByLabelText('状态码'), { target: { value: '404' } }); fireEvent.change(screen.getByLabelText('起始（UTC）'), { target: { value: '2026-10-01' } }); fireEvent.change(screen.getByLabelText('截止（UTC）'), { target: { value: '2026-10-23' } });
    await user.click(screen.getByRole('button', { name: /方法/ })); await user.click(screen.getByRole('option', { name: 'POST' }));
    await user.click(within(screen.getByRole('form', { name: '拦截监控筛选' })).getByRole('button', { name: /白名单/ })); await user.click(screen.getByRole('option', { name: '否' }));
    await user.click(screen.getByRole('button', { name: '查询' })); await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(5));
    const params = fetcher.mock.calls.slice(-2).map(([url]) => { const query = new URL(url, 'https://test.invalid').searchParams; query.delete('limit'); query.delete('offset'); return Object.fromEntries(query); });
    expect(params[0]).toEqual(params[1]); expect(params[0]).toMatchObject({ endpoint_host: 'TEST.example', endpoint_path: '/orders', status: '404', method: 'POST', is_whitelisted: 'false', from: '2026-10-01', to: '2026-10-23', allTime: 'true' });
    expect(window.location.search).toContain('endpoint_host=TEST.example'); expect(window.location.search).not.toContain('offset=100');
  });
  it('drills down from errors and distributions, preserving the applied range', async () => {
    const fetcher = api(); const user = userEvent.setup({ delay: null }); mount(); await within(screen.getByRole('region', { name: '总请求数' })).findByText('1,537');
    const from = (screen.getByLabelText('起始（UTC）') as HTMLInputElement).value;
    await user.click(screen.getByRole('button', { name: '筛选错误请求' })); await waitFor(() => expect(fetcher.mock.calls.at(-1)?.[0]).toContain('hasError=true'));
    expect(window.location.search).toContain('hasError=true'); expect(window.location.search).toContain('range=7'); expect(screen.getByLabelText('起始（UTC）')).toHaveValue(from);
    await user.click(screen.getByText('每日明细与分布')); await user.click(screen.getByRole('button', { name: 'TEST_<script>.example' }));
    await waitFor(() => expect(fetcher.mock.calls.at(-1)?.[0]).toContain('endpoint_host=TEST_'));
  });
  it.each([[true, false], [false, true], [false, false]])('requests only server-authorized sections: stats %s records %s', async (interceptStats, interceptRequests) => {
    const fetcher = api(); mount({ ...capabilities, interceptStats, interceptRequests }); await act(async () => {});
    expect(fetcher.mock.calls.some(([url]) => url.includes('/stats?'))).toBe(interceptStats);
    expect(fetcher.mock.calls.some(([url]) => url.includes('/requests?'))).toBe(interceptRequests);
    if (!interceptRequests) expect(screen.queryByRole('button', { name: '查看详情' })).toBeNull();
  });
  it('fails closed on missing visibility hints', async () => {
    const fetcher = api(); render(<InterceptMonitor bootstrap={{ ...bootstrap, pageCapabilities: undefined }} />); await act(async () => {}); expect(fetcher).not.toHaveBeenCalled();
  });
  it('applies quick date ranges immediately and restores URL state on browser back', async () => {
    window.history.replaceState(null, '', '/tts/v2/pages/intercept-stats?allTime=true&endpoint_host=TEST.old&offset=100');
    const fetcher = api(); const user = userEvent.setup({ delay: null }); mount(); await within(screen.getByRole('region', { name: '总请求数' })).findByText('1,537');
    expect(screen.getByLabelText('起始（UTC）')).toHaveValue(''); expect(fetcher.mock.calls.some(([url]) => url.includes('offset=100'))).toBe(true);
    const count = fetcher.mock.calls.length;
    await user.click(screen.getByRole('button', { name: '今日' }));
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(count + 2));
    expect(window.location.search).toContain('range=1');
    expect(window.location.search).toContain('endpoint_host=TEST.old');
    expect(window.location.search).not.toContain('offset=100');
    expect(fetcher.mock.calls.slice(-2).every(([url]) => {
      const params = new URL(url, 'https://test.invalid').searchParams;
      return params.get('from') === params.get('to') && params.get('endpoint_host') === 'TEST.old' && Number(params.get('offset') ?? 0) === 0;
    })).toBe(true);
    window.history.replaceState(null, '', '/tts/v2/pages/intercept-stats?allTime=true&endpoint_host=TEST.restored&offset=100');
    act(() => window.dispatchEvent(new PopStateEvent('popstate')));
    expect(screen.getByLabelText('域名（精确）')).toHaveValue('TEST.restored'); await waitFor(() => expect(fetcher.mock.calls.at(-1)?.[0]).toContain('offset=100'));
  });
  it('applies quick date ranges on click while keeping applied filters and uncommitted drafts', async () => {
    window.history.replaceState(null, '', '/tts/v2/pages/intercept-stats?range=7&endpoint_host=TEST.applied&offset=100');
    const fetcher = api(); const user = userEvent.setup({ delay: null }); mount(); await within(screen.getByRole('region', { name: '总请求数' })).findByText('1,537');
    fireEvent.change(screen.getByLabelText('域名（精确）'), { target: { value: 'TEST.draft' } });
    fireEvent.change(screen.getByLabelText('状态码'), { target: { value: '404' } });
    const count = fetcher.mock.calls.length;
    await user.click(screen.getByRole('button', { name: '最近 30 天' }));
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(count + 2));
    expect(window.location.search).toContain('range=30'); expect(window.location.search).toContain('endpoint_host=TEST.applied');
    expect(window.location.search).not.toContain('TEST.draft'); expect(window.location.search).not.toContain('status=404');
    expect(window.location.search).not.toContain('offset=100');
    expect(fetcher.mock.calls.slice(-2).every(([url]) => {
      const params = new URL(url, 'https://test.invalid').searchParams;
      return params.get('endpoint_host') === 'TEST.applied' && params.get('status') === null && Boolean(params.get('from')) && Boolean(params.get('to')) && Number(params.get('offset') ?? 0) === 0;
    })).toBe(true);
    expect(screen.getByLabelText('域名（精确）')).toHaveValue('TEST.draft');
    expect(screen.getByLabelText('状态码')).toHaveValue('404');
    expect(screen.getByLabelText('截止（UTC）')).toHaveValue(new Date().toISOString().slice(0, 10));

    const after30 = fetcher.mock.calls.length;
    await user.click(screen.getByRole('button', { name: '不限时间' }));
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(after30 + 2));
    expect(window.location.search).toContain('allTime=true'); expect(window.location.search).not.toContain('range=');
    expect(window.location.search).not.toContain('from='); expect(window.location.search).not.toContain('to=');
    expect(screen.getByLabelText('起始（UTC）')).toHaveValue(''); expect(screen.getByLabelText('截止（UTC）')).toHaveValue('');
    expect(screen.getByLabelText('域名（精确）')).toHaveValue('TEST.draft'); expect(screen.getByLabelText('状态码')).toHaveValue('404');
    expect(window.location.search).not.toContain('endpoint_host=TEST.draft'); expect(window.location.search).not.toContain('status=404');

    const afterAllTime = fetcher.mock.calls.length;
    await user.click(screen.getByRole('button', { name: '今日' }));
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(afterAllTime + 2));
    await user.click(screen.getByRole('button', { name: '今日' }));
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(afterAllTime + 4));
    expect(window.location.search).toContain('range=1');
    expect(screen.getByLabelText('域名（精确）')).toHaveValue('TEST.draft');
  });
  it('rejects reversed dates without changing query or fetching', async () => {
    const fetcher = api(); const user = userEvent.setup({ delay: null }); mount(); await within(screen.getByRole('region', { name: '总请求数' })).findByText('1,537');
    fireEvent.change(screen.getByLabelText('起始（UTC）'), { target: { value: '2026-10-24' } }); fireEvent.change(screen.getByLabelText('截止（UTC）'), { target: { value: '2026-10-01' } });
    await user.click(screen.getByRole('button', { name: '查询' })); expect(await screen.findByText('请检查筛选条件')).toBeVisible(); expect(fetcher).toHaveBeenCalledTimes(2);
  });
  it('does not drill counters outside an opposing applied predicate', async () => {
    window.history.replaceState(null, '', '/tts/v2/pages/intercept-stats?allTime=true&hasError=false&is_whitelisted=false');
    const fetcher = vi.fn(async (url: string) => json(url.includes('/stats?') ? { ...stats, error_requests: 0, whitelisted_requests: 0 } : rows));
    vi.stubGlobal('fetch', fetcher); mount(); await within(screen.getByRole('region', { name: '总请求数' })).findByText('1,537');
    const errors = screen.getByRole('button', { name: '筛选错误请求' }); const whitelist = screen.getByRole('button', { name: '筛选白名单命中' });
    expect(errors).toBeDisabled(); expect(whitelist).toBeDisabled();
    fireEvent.click(errors); fireEvent.click(whitelist); expect(fetcher).toHaveBeenCalledTimes(2);
    expect(window.location.search).toContain('hasError=false'); expect(window.location.search).toContain('is_whitelisted=false');
  });
  it('refreshes the relative default after UTC midnight and keeps both reads in the same range', async () => {
    vi.useFakeTimers(); vi.setSystemTime(new Date('2026-12-03T23:59:00Z'));
    const fetcher = api(); mount(); await act(async () => {});
    expect(screen.getByLabelText('截止（UTC）')).toHaveValue('2026-12-03'); expect(window.location.search).toContain('range=7');
    vi.setSystemTime(new Date('2026-12-04T00:01:00Z')); fireEvent.click(screen.getByRole('button', { name: '刷新全部' })); await act(async () => {});
    expect(screen.getByLabelText('截止（UTC）')).toHaveValue('2026-12-04'); expect(fetcher).toHaveBeenCalledTimes(4);
    expect(fetcher.mock.calls.slice(-2).every(([url]) => new URL(url, 'https://test.invalid').searchParams.get('to') === '2026-12-04')).toBe(true);
  });
  it('retries failed statistics without refetching or clearing working records', async () => {
    let attempts = 0;
    const fetcher = vi.fn(async (url: string) => url.includes('/stats?')
      ? attempts++ === 0 ? json({}, 403) : json(stats) : json({ ...rows, total: 0 }));
    vi.stubGlobal('fetch', fetcher); const user = userEvent.setup({ delay: null }); mount();
    expect(await screen.findByText(/HTTP 403/)).toBeVisible(); expect(await screen.findByText('暂无记录')).toBeVisible();
    await user.click(screen.getByRole('button', { name: '重试统计' }));
    await within(screen.getByRole('region', { name: '总请求数' })).findByText('1,537');
    expect(fetcher.mock.calls.filter(([url]) => url.includes('/requests?'))).toHaveLength(1);
  });
  it('aborts old query reads and ignores late aggregates and metadata', async () => {
    window.history.replaceState(null, '', '/tts/v2/pages/intercept-stats?allTime=true&endpoint_host=TEST.old');
    const pending: ((value: Response) => void)[] = []; const signals: AbortSignal[] = [];
    vi.stubGlobal('fetch', vi.fn((url: string, init: RequestInit) => {
      if (url.includes('endpoint_host=TEST.old')) { signals.push(init.signal as AbortSignal); return new Promise<Response>((resolve) => pending.push(resolve)); }
      return Promise.resolve(json(url.includes('/stats?') ? stats : rows));
    }));
    const user = userEvent.setup({ delay: null }); mount();
    fireEvent.change(screen.getByLabelText('域名（精确）'), { target: { value: 'TEST.new' } }); await user.click(screen.getByRole('button', { name: '查询' }));
    await within(screen.getByRole('region', { name: '总请求数' })).findByText('1,537'); expect(signals.every((signal) => signal.aborted)).toBe(true);
    await act(async () => { pending[0](json({ ...stats, total_requests: 666 })); pending[1](json({ ...rows, total: 999 })); });
    expect(screen.queryByText('666')).toBeNull(); expect(screen.queryByText('共 999 条')).toBeNull();
  });
  it.each([null, {}, { ...stats, error_requests: null }, { ...stats, by_host: [{ label: 'TEST', count: -1, percentage: '20' }] }, { ...stats, daily: [{ date: '2026-02-31', count: 1 }] }])('rejects malformed aggregates while records remain usable %#', async (payload) => {
    vi.stubGlobal('fetch', vi.fn(async (url: string, _init?: RequestInit) => json(url.includes('/stats?') ? payload : { ...rows, total: 0 })));
    mount(); expect(await screen.findByText('统计响应格式错误')).toBeVisible(); expect(await screen.findByText('暂无记录')).toBeVisible();
  });
});

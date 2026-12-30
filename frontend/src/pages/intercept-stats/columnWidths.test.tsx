import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import InterceptMonitor from './index';
import type { PageCapabilities } from '../../shared/contracts';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化表格的列最小宽度：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

// 1200px 视口下分布表 3 列每列 400px，测不出窄屏挤压。
// 这里把虚拟表格视口收窄到 290px（3 列各约 97px），复现窄屏列宽。
for (const [name, value] of [['clientWidth', 290], ['scrollWidth', 290]] as const) {
  Object.defineProperty(HTMLElement.prototype, name, {
    configurable: true,
    get(this: HTMLElement) {
      return this.closest('[data-erp-virtual-table]') ? value : 0;
    },
  });
}

vi.mock('uplot-react', () => ({ default: ({ data }: { data: number[][] }) => <div data-testid="TEST_plot_data">{JSON.stringify(data)}</div> }));

// 分布表里不换行的数字列与表头必须保留最小宽度，否则内容会溢出自己的列并压到相邻单元格。
function columnWidth(table: HTMLElement, name: string) {
  const header = within(table).getByRole('columnheader', { name });
  const wrapper = header.closest('[role="presentation"]') as HTMLElement | null;
  return Number.parseFloat(wrapper?.style.width ?? '0');
}

const capabilities: PageCapabilities = { runtimeConfigs: false, interceptConfigs: false, interceptStats: true, interceptRequests: false };
const bootstrap = { rootPath: '/tts', pageId: 'intercept-stats', navigation: [], releaseId: 'TEST', pageCapabilities: capabilities };
const stats = { total_requests: 1537, whitelisted_requests: 1001, today_requests: 11, error_requests: 7,
  by_host: [{ label: 'TEST_<script>.example', count: 1234567, percentage: '99.7' }],
  by_method: [{ label: 'GET', count: 1234567, percentage: '88.8' }],
  by_status: [{ label: '未知', count: 1234567, percentage: '77.7' }],
  daily: [{ date: '2026-10-23', count: 12 }] };
const json = (data: unknown) => new Response(JSON.stringify(data), { status: 200 });

beforeEach(() => window.history.replaceState(null, '', '/tts/v2/pages/intercept-stats'));
afterEach(() => { toastQueue.clear(); vi.unstubAllGlobals(); window.history.replaceState(null, '', '/'); });

describe('拦截统计 分布表列最小宽度', () => {
  it('给不换行的请求数与占比列保留最小宽度', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json(stats)));
    const user = userEvent.setup({ delay: null });
    render(<><InterceptMonitor bootstrap={bootstrap} /><Toast.Provider /></>);
    await within(screen.getByRole('region', { name: '总请求数' })).findByText('1,537');
    await user.click(screen.getByText('每日明细与分布'));
    for (const name of ['域名分布', '方法分布', '状态码分布']) {
      const table = await screen.findByRole('grid', { name });
      expect(columnWidth(table, '请求数'), name + ' / 请求数').toBeGreaterThanOrEqual(96);
      expect(columnWidth(table, '占比（服务端）'), name + ' / 占比（服务端）').toBeGreaterThanOrEqual(104);
    }
  });
});

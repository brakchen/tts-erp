import { render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import RequestRecords from './index';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化表格的列最小宽度：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

// 1200px 视口下拦截记录 8 列每列 150px，已经大于这几列的最小宽度，测不出窄屏挤压。
// 这里把虚拟表格视口收窄到 780px（小于各列最小宽度合计 1020px），让列 minWidth 真正成为约束，同时保证右侧列仍在挂载窗口内。
for (const [name, value] of [['clientWidth', 780], ['scrollWidth', 780]] as const) {
  Object.defineProperty(HTMLElement.prototype, name, {
    configurable: true,
    get(this: HTMLElement) {
      return this.closest('[data-erp-virtual-table]') ? value : 0;
    },
  });
}

// 虚拟化表格按 1fr 均分列宽；不换行的时间列标题与「查看详情」按钮必须保留最小宽度，
// 否则内容会溢出自己的列并压到相邻单元格。
function columnWidth(table: HTMLElement, name: string) {
  const header = within(table).getByRole('columnheader', { name });
  const wrapper = header.closest('[role="presentation"]') as HTMLElement | null;
  return Number.parseFloat(wrapper?.style.width ?? '0');
}

const bootstrap = { rootPath: '/tts', pageId: 'intercept-stats', navigation: [], releaseId: 'TEST' };
const row = { request_id: 'TEST_request_0', method: 'OPTIONS', endpoint_host: 'TEST.example', endpoint_path: '/orders',
  captured_at: '2026-10-23T10:00:00.123Z', response_status: 429, duration_ms: 999999, is_whitelisted: true };
const json = (data: unknown) => new Response(JSON.stringify(data), { status: 200 });

afterEach(() => { vi.unstubAllGlobals(); });

describe('拦截请求记录 列最小宽度', () => {
  it('给时间戳、方法、耗时与详情按钮列保留最小宽度', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ requests: [row], total: 1, limit: 100, offset: 0 })));
    render(<RequestRecords bootstrap={bootstrap} query="allTime=true" offset={0} refresh={0} requestId={null} onPage={() => {}} onSelect={() => {}} />);
    const table = await screen.findByRole('grid', { name: '拦截记录' });
    expect(await within(table).findByText('查看详情')).toBeVisible();
    expect(columnWidth(table, '时间（UTC）')).toBeGreaterThanOrEqual(216);
    expect(columnWidth(table, '方法')).toBeGreaterThanOrEqual(96);
    expect(columnWidth(table, '域名')).toBeGreaterThanOrEqual(160);
    expect(columnWidth(table, '路径')).toBeGreaterThanOrEqual(180);
    expect(columnWidth(table, '状态')).toBeGreaterThanOrEqual(80);
    expect(columnWidth(table, '耗时')).toBeGreaterThanOrEqual(104);
    expect(columnWidth(table, '白名单')).toBeGreaterThanOrEqual(88);
    expect(columnWidth(table, '详情')).toBeGreaterThanOrEqual(96);
  });
});

import { render, screen, within } from '@testing-library/react';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, expect, it, vi } from 'vitest';
import InterceptConfigs from './index';
import type { PageProps } from '../../shared/contracts';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();
// 拦截配置 11 列最小宽度合计 1788px：把虚拟视口设成与网格 min-w-[120rem]（1920px）一致，保证 11 列都挂载。
// 虚拟化器的可见矩形还会与 window 视口取交集（jsdom 默认 1024），因此同步放宽 innerWidth。
Object.defineProperty(window, 'innerWidth', { configurable: true, value: 2400 });
for (const name of ['clientWidth', 'scrollWidth'] as const) {
  Object.defineProperty(HTMLElement.prototype, name, {
    configurable: true,
    get(this: HTMLElement) { return this.closest('[data-erp-virtual-table]') ? 1920 : 0; },
  });
}

const props: PageProps = { bootstrap: { rootPath: '/tts', pageId: 'intercept-configs', navigation: [], releaseId: 'TEST', roleCapabilities: { readwrite: true, admin: false } } };
const row = { id: 41, domain: 'TEST.example', endpoint: '/api/*', mode: 'whitelist', capture_headers: true, capture_body: false, description: null, tags: ['TEST_tag'], enabled: true, created_at: null, updated_at: null };
const json = (data: unknown) => new Response(JSON.stringify(data), { status: 200 });

afterEach(() => { toastQueue.clear(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

function columnWidth(table: HTMLElement, name: string): number {
  const header = within(table).getByRole('columnheader', { name });
  const wrapper = header.closest<HTMLElement>('[role="presentation"]');
  return Number.parseFloat(wrapper?.style.width ?? '');
}

it('拦截配置的 nowrap 列保留实测最小宽度，内容不溢出到相邻列', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json({ configs: [row], total: 1 })));
  render(<><InterceptConfigs {...props} /><Toast.Provider /></>);
  const grid = await screen.findByRole('grid', { name: '拦截配置' });
  expect(columnWidth(grid, 'ID')).toBeGreaterThanOrEqual(192);
  expect(columnWidth(grid, '域名')).toBeGreaterThanOrEqual(236);
  expect(columnWidth(grid, 'Endpoint')).toBeGreaterThanOrEqual(236);
  expect(columnWidth(grid, '描述')).toBeGreaterThanOrEqual(236);
  expect(columnWidth(grid, '标签')).toBeGreaterThanOrEqual(188);
  expect(columnWidth(grid, '操作')).toBeGreaterThanOrEqual(288);
});

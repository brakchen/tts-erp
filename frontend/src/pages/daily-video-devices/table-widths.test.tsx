import { render, screen, within } from '@testing-library/react';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, expect, it, vi } from 'vitest';
import DailyVideoDevices from './index';
import type { PageProps } from '../../shared/contracts';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();
// 表格只在 md 及以上显示；把网格视口压到旧的下限 736px（小于各列最小宽度合计 1204px），让列 minWidth 成为约束。
for (const name of ['clientWidth', 'scrollWidth'] as const) {
  Object.defineProperty(HTMLElement.prototype, name, {
    configurable: true,
    get(this: HTMLElement) { return this.closest('[data-erp-virtual-table]') ? 736 : 0; },
  });
}

const props: PageProps = { bootstrap: { rootPath: '/tts', pageId: 'daily-video-devices', navigation: [], releaseId: 'TEST', roleCapabilities: { readwrite: true, admin: false } } };
const binding = { deviceSerial: 'TESTDEV1', shopPk: 4, machineLabel: 'TEST-1号机', machineIndex: 1, enabled: true, rowVersion: 1, updatedAt: '2026-12-06T10:00:00+08:00' };
const json = (data: unknown) => new Response(JSON.stringify(data), { status: 200 });

afterEach(() => { toastQueue.clear(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it('设备绑定的操作列保留最小宽度，窄屏平板下按钮不溢出到最近更新列', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (String(url).startsWith('/tts/v2/daily-video/device-bindings')) return json({ items: [binding], serverTime: '2026-12-06T10:00:00+08:00' });
    if (String(url).startsWith('/tts/v2/commerce/channel-accounts')) return json([{ id: 4, shop_id: 'TEST', shop_alias: 'TEST店铺', account_name: null }]);
    return json({});
  }));
  render(<><DailyVideoDevices {...props} /><Toast.Provider /></>);
  const grid = await screen.findByRole('grid', { name: '设备绑定列表' });
  const header = within(grid).getByRole('columnheader', { name: '操作' });
  const wrapper = header.closest<HTMLElement>('[role="presentation"]');
  expect(Number.parseFloat(wrapper?.style.width ?? '')).toBeGreaterThanOrEqual(316);
});

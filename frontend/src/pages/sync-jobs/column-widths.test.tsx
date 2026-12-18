import { render, screen, within } from '@testing-library/react';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';
import Page from './index';

stubVirtualTableSizes({ viewportWidth: 1600 });

const props: PageProps = { bootstrap: { rootPath: '/tts', pageId: 'sync-jobs', navigation: [], releaseId: 'TEST', roleCapabilities: { readwrite: true, admin: false } } };
const stamp = '2026-10-24T13:00:00Z';
const job = {
  job_name: 'tiktok.orders', module_path: 'TEST_jobs.orders', entrypoint: 'run', interval_seconds: 3600,
  is_tiktok: true, enabled: false, scope_type: 'tiktok_shop',
  last_status: { job_name: 'tiktok.orders', interval_seconds: 3600, last_run_at: stamp, last_finished_at: null, last_status: 'running', last_error: null, next_expected_at: stamp, lag_seconds: 0, cycles_late: 0, severity: 'crit' },
};
const data = { server_time: stamp, jobs: [job], tiktok_shops: [{ shop_pk: 41, shop_id: '90071992547409931234', account_name: 'TEST 店铺', status: 'active' }] };
const json = (value: unknown) => new Response(JSON.stringify(value), { status: 200, headers: { 'Content-Type': 'application/json' } });

function width(grid: HTMLElement, name: string) {
  const header = within(grid).getByRole('columnheader', { name });
  const wrapper = header.closest<HTMLElement>('[role="presentation"]');
  if (!wrapper) throw new Error('缺少列包装层: ' + name);
  return Number.parseFloat(wrapper.style.width);
}

afterEach(() => { toastQueue.clear(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe('定时任务列最小宽度', () => {
  it('任务与立即执行列不窄于内容所需宽度', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json(data)));
    render(<><Page bootstrap={props.bootstrap} /><Toast.Provider /></>);
    const grid = await screen.findByRole('grid', { name: '定时任务' });
    expect(width(grid, '任务')).toBeGreaterThanOrEqual(248);
    expect(width(grid, '周期')).toBeGreaterThanOrEqual(100);
    expect(width(grid, '状态')).toBeGreaterThanOrEqual(272);
    expect(width(grid, '上次运行')).toBeGreaterThanOrEqual(220);
    expect(width(grid, '立即执行')).toBeGreaterThanOrEqual(296);
  });
});

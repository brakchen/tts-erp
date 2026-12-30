import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import VideoGeneration from './index';

const props: PageProps = {
  bootstrap: {
    rootPath: '/tts',
    pageId: 'video-generation',
    navigation: [],
    releaseId: 'TEST',
    roleCapabilities: { readwrite: true, admin: false },
  },
};

const liveBatch = { id: 'TEST_batch_live', workflowId: 'motion-sol16', workflowVersion: 1, total: 5, mode: 'live', status: 'PLANNED' };
const dryBatch = { id: 'TEST_batch_dry', workflowId: 'motion-sol', workflowVersion: 1, total: 2, mode: 'dry-run', status: 'PLANNED' };
const provider = { id: 'TEST_profile_aigate', provider: 'aigate', enabled: true, config: { areaName: '华东一区' } };
const disabledProvider = { id: 'TEST_profile_off', provider: 'runninghub', enabled: false };
const skus = [
  { skuName: 'TEST_SKU_4090', vmSize: 'ecs.gn8is.4xlarge', cpuCore: 16, memorySize: 64, sysDiskSize: 100, maxGpuCount: 2, price: '12.50' },
  { skuName: 'TEST_SKU_A100', vmSize: 'ecs.gn7e.8xlarge', cpuCore: 32, memorySize: 128, sysDiskSize: 200, maxGpuCount: 4, price: '25.00' },
];
const estimateResponse = {
  jobCount: 5,
  gpuCount: 2,
  benchmarkSeconds: '233.53',
  estimatedSeconds: '701.04',
  estimatedCompletedAt: '2026-12-30T15:30:00+08:00',
  assumptions: ['按 2 卡计算，每卡同时只处理 1 个任务', '实例在批次内复用'],
};

const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });

interface MockOptions {
  batches?: () => unknown[];
  command?: (path: string, init: RequestInit) => Promise<Response> | Response;
}

function mockApi({ batches = () => [liveBatch, dryBatch], command }: MockOptions = {}) {
  return vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const path = String(input);
    if ((init.method ?? 'GET') !== 'GET') {
      if (command) return command(path, init);
      return json({}, 404);
    }
    if (path.endsWith('/v2/video-generation/batches')) return json({ items: batches() });
    if (path.endsWith('/v2/video-generation/providers')) return json({ items: [provider, disabledProvider] });
    if (path.includes('/skus?')) return json({ items: skus });
    return json({}, 404);
  });
}

async function openDialog(user: ReturnType<typeof userEvent.setup>, id = liveBatch.id) {
  render(<><VideoGeneration {...props} /><Toast.Provider /></>);
  await user.click(await screen.findByRole('button', { name: `确认派发 ${id}` }));
  return screen.findByRole('dialog', { name: '确认批次派发' });
}

async function choose(dialog: HTMLElement, user: ReturnType<typeof userEvent.setup>, label: string | RegExp, option: string | RegExp) {
  await user.click(within(dialog).getByLabelText(label));
  await user.click(await screen.findByRole('option', { name: option }));
}

afterEach(() => {
  toastQueue.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('视频生成批次派发确认', () => {
  it('查询供应商 SKU、按 maxGpuCount 选择卡数，并只渲染服务端返回的预估结果', async () => {
    const user = userEvent.setup();
    let releaseEstimate: ((response: Response) => void) | undefined;
    const bodies: unknown[] = [];
    const fetcher = mockApi({
      command: async (path, init) => {
        if (path.endsWith('/estimate')) {
          bodies.push(JSON.parse(String(init.body)));
          return new Promise<Response>((resolve) => { releaseEstimate = resolve; });
        }
        return json({}, 404);
      },
    });
    vi.stubGlobal('fetch', fetcher);

    const dialog = await openDialog(user);
    expect(within(dialog).queryByText('预计完成时间')).toBeNull();
    await choose(dialog, user, '供应商', /aigate/);

    await waitFor(() => expect(fetcher.mock.calls.some(([path]) =>
      decodeURIComponent(String(path)) === '/tts/v2/video-generation/providers/TEST_profile_aigate/skus?areaName=华东一区')).toBe(true));
    expect(await within(dialog).findByText(/不代表实时库存/)).toBeVisible();
    expect(screen.queryByRole('option', { name: disabledProvider.id })).toBeNull();

    await choose(dialog, user, 'SKU', 'TEST_SKU_4090');
    await user.click(within(dialog).getByLabelText('卡数（GPU）'));
    expect(screen.getByRole('option', { name: '1 卡' })).toBeVisible();
    expect(screen.getByRole('option', { name: '2 卡' })).toBeVisible();
    expect(screen.queryByRole('option', { name: '3 卡' })).toBeNull();
    await user.click(screen.getByRole('option', { name: '2 卡' }));

    expect(within(dialog).queryByText('预计完成时间')).toBeNull();
    await user.click(within(dialog).getByRole('button', { name: '计算预计时间' }));
    expect(bodies).toEqual([{ providerProfileId: provider.id, skuName: 'TEST_SKU_4090', gpuCount: 2 }]);
    expect(within(dialog).queryByText('预计完成时间')).toBeNull();

    await act(async () => { releaseEstimate?.(json(estimateResponse)); });
    expect(await within(dialog).findByText('预计完成时间')).toBeVisible();
    expect(within(dialog).getByText('701.04 秒')).toBeVisible();
    expect(within(dialog).getByText(estimateResponse.estimatedCompletedAt)).toBeVisible();
    expect(within(dialog).getAllByText(/不含开机、下载、排队和人工复核/).length).toBeGreaterThan(0);
    expect(within(dialog).getByText(/按 2 卡计算，每卡同时只处理 1 个任务/)).toBeVisible();
  });

  it('支持自定义 areaName 重新查询 SKU', async () => {
    const user = userEvent.setup();
    const fetcher = mockApi();
    vi.stubGlobal('fetch', fetcher);
    const dialog = await openDialog(user);
    await choose(dialog, user, '供应商', /aigate/);

    const area = within(dialog).getByLabelText('区域 areaName');
    expect(area).toHaveValue('华东一区');
    await user.clear(area);
    await user.click(within(dialog).getByRole('button', { name: '查询 SKU' }));
    expect(await screen.findByText('请填写区域 areaName')).toBeVisible();

    await user.type(area, '华南二区');
    await user.click(within(dialog).getByRole('button', { name: '查询 SKU' }));
    await waitFor(() => expect(fetcher.mock.calls.some(([path]) =>
      decodeURIComponent(String(path)).endsWith('/providers/TEST_profile_aigate/skus?areaName=华南二区'))).toBe(true));
  });

  it('live 批次勾选付费确认后才能启动，且双击只提交一次', async () => {
    const user = userEvent.setup();
    let releaseStart: ((response: Response) => void) | undefined;
    const starts: unknown[] = [];
    const fetcher = mockApi({
      batches: () => starts.length ? [{ ...liveBatch, status: 'ACTIVE' }] : [liveBatch],
      command: async (path, init) => {
        if (path.endsWith('/estimate')) return json(estimateResponse);
        if (path.endsWith('/start')) {
          starts.push(JSON.parse(String(init.body)));
          return new Promise<Response>((resolve) => { releaseStart = resolve; });
        }
        return json({}, 404);
      },
    });
    vi.stubGlobal('fetch', fetcher);

    const dialog = await openDialog(user);
    const confirm = within(dialog).getByRole('button', { name: '确认启动' });
    expect(confirm).toBeDisabled();
    await choose(dialog, user, '供应商', /aigate/);
    await user.click(await within(dialog).findByRole('button', { name: '查询 SKU' }));
    await choose(dialog, user, 'SKU', 'TEST_SKU_4090');
    expect(confirm).toBeDisabled();

    await user.click(within(dialog).getByRole('button', { name: '计算预计时间' }));
    await within(dialog).findByText('预计完成时间');
    expect(confirm).toBeDisabled();

    await user.click(within(dialog).getByRole('checkbox', { name: /付费派发/ }));
    expect(confirm).toBeEnabled();
    await user.dblClick(confirm);
    expect(starts).toEqual([{ providerProfileId: provider.id, skuName: 'TEST_SKU_4090', gpuCount: 1, confirmPaid: true }]);
    expect(confirm).toBeDisabled();

    await act(async () => { releaseStart?.(json({ ...liveBatch, status: 'ACTIVE' })); });
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '确认批次派发' })).toBeNull());
    expect(starts).toHaveLength(1);
    expect(await screen.findByText('批次已启动')).toBeVisible();
  });

  it('写结果不明时先重读原批次、保留输入且不自动重放', async () => {
    const user = userEvent.setup();
    let startCalls = 0;
    const batchReads = vi.fn();
    const fetcher = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
      const path = String(input);
      if ((init.method ?? 'GET') === 'GET' && path.endsWith('/v2/video-generation/batches')) {
        batchReads();
        return json({ items: [liveBatch] });
      }
      if (path.endsWith('/start')) {
        startCalls += 1;
        throw new TypeError('TEST_network_lost');
      }
      if (path.endsWith('/providers')) return json({ items: [provider] });
      if (path.includes('/skus?')) return json({ items: skus });
      return json({}, 404);
    });
    vi.stubGlobal('fetch', fetcher);

    const dialog = await openDialog(user);
    await choose(dialog, user, '供应商', /aigate/);
    await choose(dialog, user, 'SKU', 'TEST_SKU_4090');
    await user.click(within(dialog).getByRole('checkbox', { name: /付费派发/ }));

    const before = batchReads.mock.calls.length;
    await user.click(within(dialog).getByRole('button', { name: '确认启动' }));
    expect(await screen.findByText('启动结果未确认')).toBeVisible();
    expect(batchReads.mock.calls.length).toBeGreaterThan(before);
    expect(startCalls).toBe(1);
    expect(screen.getByRole('dialog', { name: '确认批次派发' })).toBeVisible();
    expect(within(dialog).getByRole('checkbox', { name: /付费派发/ })).toBeChecked();
    expect(within(dialog).getByLabelText('SKU')).toHaveTextContent('TEST_SKU_4090');
  });

  it('写结果不明但重读发现原批次已启动时关闭弹窗并提示已核实', async () => {
    const user = userEvent.setup();
    let currentStatus = liveBatch.status;
    const fetcher = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
      const path = String(input);
      if ((init.method ?? 'GET') === 'GET' && path.endsWith('/v2/video-generation/batches')) {
        return json({ items: [{ ...liveBatch, status: currentStatus }] });
      }
      if (path.endsWith('/start')) {
        currentStatus = 'ACTIVE';
        return json({ detail: 'BAD_GATEWAY' }, 502);
      }
      if (path.endsWith('/providers')) return json({ items: [provider] });
      if (path.includes('/skus?')) return json({ items: skus });
      return json({}, 404);
    });
    vi.stubGlobal('fetch', fetcher);

    const dialog = await openDialog(user);
    await choose(dialog, user, '供应商', /aigate/);
    await choose(dialog, user, 'SKU', 'TEST_SKU_4090');
    await user.click(within(dialog).getByRole('checkbox', { name: /付费派发/ }));
    await user.click(within(dialog).getByRole('button', { name: '确认启动' }));

    expect(await screen.findByText('已核实批次已启动')).toBeVisible();
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '确认批次派发' })).toBeNull());
  });

  it('不把畸形批次响应当作空列表，且只读用户看不到派发入口', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ items: 'bad' })));
    const { unmount } = render(<><VideoGeneration bootstrap={{ ...props.bootstrap, roleCapabilities: { readwrite: false, admin: false } }} /><Toast.Provider /></>);
    expect(await screen.findByText('批次列表读取失败')).toBeVisible();
    expect(screen.queryByText('暂无待确认批次')).toBeNull();
    expect(screen.queryByRole('button', { name: /确认派发/ })).toBeNull();
    unmount();

    vi.stubGlobal('fetch', mockApi());
    render(<><VideoGeneration {...props} /><Toast.Provider /></>);
    await screen.findByText(/TEST_batch_live/);
    expect(screen.getByRole('button', { name: `确认派发 ${liveBatch.id}` })).toBeVisible();
  });

  it('列表过滤已启动批次并保留只读权限提示', async () => {
    const active = { ...liveBatch, id: 'TEST_batch_active', status: 'ACTIVE' };
    vi.stubGlobal('fetch', mockApi({ batches: () => [active] }));
    render(<><VideoGeneration bootstrap={{ ...props.bootstrap, roleCapabilities: { readwrite: false, admin: false } }} /><Toast.Provider /></>);
    expect(await screen.findByText('暂无待确认批次')).toBeVisible();
    expect(screen.getByText('当前为只读权限。')).toBeVisible();
  });
});

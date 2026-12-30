import { fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import OutfitVideo from './index';

const bootstrap: PageProps['bootstrap'] = {
  rootPath: '/tts', pageId: 'runninghub', releaseId: 'TEST', navigation: [],
  roleCapabilities: { readwrite: true, admin: true },
};
const names = ['薄荷绿衬衫', '白色连衣裙', '黑色西装', '印花T恤', '米色针织开衫', '浅蓝牛仔外套', '印花半裙', '卡其风衣', '灰色连帽卫衣', '真丝衬衫', '运动套装', '针织连衣裙'];
const ids = ['mint', 'dress', 'suit', 'tee', 'cardigan', 'denim', 'skirt', 'trench', 'hoodie', 'silk', 'sport', 'knit-dress'];

function mediaAsset(id: string, filename: string, kind: 'image' | 'video') {
  return {
    asset_id: id,
    kind,
    filename,
    content_type: kind === 'image' ? 'image/png' : 'video/mp4',
    size_bytes: 100,
    description: null,
    tags: [],
    status: 'ready',
    failure_reason: null,
    uploaded_at: null,
    uploaded_by_prefix: null,
    created_at: '2026-12-30T00:00:00Z',
    url: null,
    url_expires_at: null,
    captionUrl: null,
    captionLanguage: null,
  };
}

const assets = names.map((filename, index) => mediaAsset(String(index + 1), filename, 'image'));
const videos = [1, 2, 3].map((index) => mediaAsset(String(100 + index), `参考视频 ${index}`, 'video'));
const json = (data: unknown) => new Response(JSON.stringify(data), { status: 200 });

interface MockOptions {
  batches?: Record<string, unknown>[];
  batchDetail?: Record<string, unknown>;
  qcDashboard?: Record<string, unknown>;
}

function mockFetch(options: MockOptions = {}) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.includes('/v2/media/assets')) {
      const isVideo = url.includes('kind=video');
      return json({ items: isVideo ? videos : assets, total: isVideo ? 3 : 12, limit: 24, offset: 0, nextCursor: null });
    }
    if (url.includes('/v2/video-generation/downloads/export') && init?.method === 'POST') {
      return json({
        id: 'export-1', state: 'ready',
        zip: { fileId: 'zip-file', sha256: 'b'.repeat(64), webViewLink: 'https://drive.google.com/file/d/zip-file/view' },
        manifest: { fileId: 'manifest-file', sha256: 'c'.repeat(64), webViewLink: 'https://drive.google.com/file/d/manifest-file/view' },
      });
    }
    if (url.includes('/v2/video-generation/downloads')) {
      return json({
        items: [{
          id: 'delivery-1', name: 'final.mp4', kind: 'original', sizeBytes: 10,
          sha256: 'a'.repeat(64), downloadEligible: true,
          webViewLink: 'https://drive.google.com/file/d/TEST/view', driveFileId: 'TEST_drive',
        }],
        total: 1, limit: 40, offset: 0,
      });
    }
    if (url.includes('/v2/video-generation/batches/batch-1')) {
      return json(options.batchDetail ?? {
        id: 'batch-1', workflowId: 'motion-sol16', workflowVersion: 1, mode: 'live', status: 'ACTIVE', total: 1,
        counts: { SUCCEEDED: 1 }, jobs: [{ id: 'job-1', batchId: 'batch-1', status: 'SUCCEEDED', productImage: { filename: '黑色西装' }, referenceVideo: { filename: '参考视频 1' } }],
        resources: [{ id: 'resource-1', status: 'READY', skuName: 'TEST_GPU', remoteId: null }],
      });
    }
    if (url.includes('/v2/video-generation/batches')) {
      return json({ items: options.batches ?? [], total: options.batches?.length ?? 0, limit: 30, offset: 0 });
    }
    if (url.includes('/v2/video-qc/dashboard')) {
      return json(options.qcDashboard ?? { jobs: [], nodes: [], counts: {}, states: {}, quality: {}, total: 0 });
    }
    if (url.includes('/v2/video-generation/providers')) return json({ items: [] });
    if (url.includes('/v2/video-generation/workflows')) return json({ items: [] });
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function renderPage() {
  return render(<><OutfitVideo bootstrap={bootstrap} /><Toast.Provider /></>);
}

function mockRects() {
  const positions = new Map(ids.map((id, index) => [id, { x: index % 6 * 100, y: Math.floor(index / 6) * 100 }]));
  for (const id of ids) {
    const element = document.querySelector(`[data-image="${ids.indexOf(id) + 1}"]`) as HTMLElement;
    const point = positions.get(id)!;
    element.getBoundingClientRect = () => ({
      x: point.x, y: point.y, left: point.x, top: point.y,
      right: point.x + 90, bottom: point.y + 90, width: 90, height: 90,
      toJSON: () => ({}),
    }) as DOMRect;
  }
  const grid = document.querySelector('#image-grid') as HTMLElement;
  grid.getBoundingClientRect = () => ({ x: 0, y: 0, left: 0, top: 0, right: 600, bottom: 200, width: 600, height: 200, toJSON: () => ({}) }) as DOMRect;
  grid.setPointerCapture = vi.fn();
  grid.releasePointerCapture = vi.fn();
  grid.hasPointerCapture = vi.fn(() => true);
  return { grid, positions };
}

afterEach(() => {
  toastQueue.clear();
  history.replaceState(null, '', '/');
});

it('supports additive mouse drag selection without a phantom click', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch();
  renderPage();
  const suit = await screen.findByLabelText('选择 黑色西装');
  const { grid, positions } = mockRects();
  const start = positions.get('suit')!;
  const end = positions.get('sport')!;

  fireEvent.pointerDown(suit, { pointerId: 1, pointerType: 'mouse', button: 0, clientX: start.x + 45, clientY: start.y + 45 });
  fireEvent.pointerMove(grid, { pointerId: 1, pointerType: 'mouse', clientX: end.x + 45, clientY: end.y + 45 });
  fireEvent.pointerUp(grid, { pointerId: 1, pointerType: 'mouse', clientX: end.x + 45, clientY: end.y + 45 });

  expect(screen.getAllByRole('checkbox', { checked: true })).toHaveLength(8);
  await user.click(suit);
  expect(screen.getAllByRole('checkbox', { checked: true })).toHaveLength(7);
});

it('initializes the reference sequence from video assets', async () => {
  mockFetch();
  renderPage();
  const sequence = await screen.findByRole('list', { name: '本批视频序列' });

  expect(await within(sequence).findByText('参考视频 1')).toBeVisible();
  expect(await within(sequence).findByText('参考视频 2')).toBeVisible();
  expect(within(sequence).queryByText('薄荷绿衬衫')).not.toBeInTheDocument();
});

it('shows generation jobs and provider resources from the batch detail', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch({ batches: [{ id: 'batch-1', workflowId: 'motion-sol16', workflowVersion: 1, mode: 'live', status: 'ACTIVE', total: 1, counts: { SUCCEEDED: 1 } }] });
  history.replaceState(null, '', '#generation');
  renderPage();

  await user.click(await screen.findByRole('button', { name: '查看批次 batch-1' }));
  expect(await screen.findByText('job-1')).toBeVisible();
  expect(screen.getByText('resource-1')).toBeVisible();
  expect(screen.getByText(/TEST_GPU/)).toBeVisible();
});

it('shows machine QC results and evidence without manual verdict actions', async () => {
  mockFetch({
    qcDashboard: {
      jobs: [{
        jobId: 'qc-1', name: 'generated-final.mp4', nodeId: 'node-1', target: null,
        state: 'done', expired: false, attempts: 1, created: '2026-12-30T00:00:00Z',
        result: { initial: '通过', final: '通过', reason: '机器检查完成', seconds: 12, version: 'qc-outfit-v3', retained: 12, rechecked: false, incidents: [] },
      }],
      nodes: [{ nodeId: 'node-1', name: '边缘节点 1', enabled: true, online: true, seen: '2026-12-30T00:00:00Z', info: { gpu: 'TEST_GPU', freeMiB: 1024, pending: 0, status: 'idle', version: '1' } }],
      counts: { 通过: 1 }, states: { done: 1 }, quality: {}, total: 1,
    },
  });
  history.replaceState(null, '', '#quality');
  renderPage();

  expect(await screen.findByText('generated-final.mp4')).toBeVisible();
  expect(screen.getAllByText('通过').length).toBeGreaterThan(0);
  expect(screen.getByText('机器检查完成')).toBeVisible();
  expect(screen.getAllByText('边缘节点 1')).toHaveLength(2);
  expect(screen.queryByText('人工通过')).not.toBeInTheDocument();
});

it('shows Drive eligibility only from the server without manual review actions', async () => {
  mockFetch();
  history.replaceState(null, '', '#downloads');
  renderPage();

  expect(await screen.findByText('Google Drive · 共享云端硬盘')).toBeVisible();
  expect(screen.getByText('final.mp4')).toBeVisible();
  expect(screen.getByRole('link', { name: '下载' })).toHaveAttribute('href', '/tts/v2/video-generation/downloads/delivery-1/content');
  expect(screen.queryByText('人工通过')).not.toBeInTheDocument();
});

it('exports selected eligible deliveries as a Drive ZIP', async () => {
  const user = userEvent.setup({ delay: null });
  const fetchMock = mockFetch();
  history.replaceState(null, '', '#downloads');
  renderPage();

  await user.click(await screen.findByRole('checkbox', { name: '选择 final.mp4' }));
  await user.click(screen.getByRole('button', { name: /导出 ZIP/ }));

  expect(await screen.findByText('zip-file')).toBeVisible();
  const exportCall = fetchMock.mock.calls.find(([url]) => url.includes('/downloads/export'));
  expect(exportCall?.[1]?.method).toBe('POST');
  expect(JSON.parse(String(exportCall?.[1]?.body))).toMatchObject({ deliveryIds: ['delivery-1'] });
});

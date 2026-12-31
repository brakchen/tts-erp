import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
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

function mediaAsset(id: string, filename: string, kind: 'image' | 'video', extra: Record<string, unknown> = {}) {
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
    ...extra,
  };
}

const assets = names.map((filename, index) => mediaAsset(String(index + 1), filename, 'image'));
const videos = [1, 2, 3].map((index) => mediaAsset(String(100 + index), `参考视频 ${index}`, 'video'));
const manyVideos = Array.from({ length: 30 }, (_, index) => mediaAsset(String(100 + index), `参考视频 ${index + 1}`, 'video'));
const packVideos = ['模板视频 A', '模板视频 B', '模板视频 C'].map((filename, index) =>
  mediaAsset(String(201 + index), filename, 'video', { url: `/TEST/pack-${index + 1}.mp4` }));
const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
const nativeShowModal = HTMLDialogElement.prototype.showModal as (() => void) | undefined;
const nativeDialogClose = HTMLDialogElement.prototype.close as (() => void) | undefined;

class Upload {
  static instances: Upload[] = [];
  status = 200;
  upload: { onprogress?: (event: ProgressEvent) => void } = {};
  onload?: () => void;
  onloadend?: () => void;
  open = vi.fn();
  setRequestHeader = vi.fn();
  abort() {}
  constructor() { Upload.instances.push(this); }
  send() {}
}

interface MockOptions {
  batches?: Record<string, unknown>[];
  batchDetail?: Record<string, unknown>;
  qcDashboard?: Record<string, unknown>;
  liveDispatch?: boolean;
  manyVideos?: boolean;
  withPack?: boolean;
  uploadedAsset?: Record<string, unknown>;
}

function mockFetch(options: MockOptions = {}) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    if (url.endsWith('/v2/media/assets/upload-url') && method === 'POST') {
      const body = JSON.parse(String(init?.body)) as { contentType: string };
      return json({
        asset_id: 900, object_key: 'TEST_900', upload_url: 'https://upload.test/TEST_900',
        upload_expires_at: '2099-01-01T00:00:00Z', required_headers: { 'Content-Type': body.contentType },
      }, 201);
    }
    if (url.includes('/v2/media/assets/') && url.endsWith('/confirm') && method === 'POST') {
      const id = url.match(/assets\/(\d+)\/confirm/)![1];
      return json({
        asset_id: Number(id), status: 'ready', object_key: 'TEST_' + id, size_bytes: 100, content_type: 'image/png',
      });
    }
    if (url.includes('/v2/media/assets/') && !url.includes('?') && method === 'GET') {
      return json(options.uploadedAsset ?? mediaAsset('900', '新上传服装', 'image'));
    }
    if (url.includes('/v2/media/assets')) {
      const isVideo = url.includes('kind=video');
      const items = isVideo ? (options.manyVideos ? manyVideos : videos) : assets;
      return json({ items, total: items.length, limit: 24, offset: 0, nextCursor: null });
    }
    if (url.includes('/v2/media/packs/7/videos')) {
      return json({ items: packVideos.map((asset, index) => ({ position: index + 1, asset })), total: packVideos.length });
    }
    if (url.includes('/v2/media/packs')) {
      const items = options.withPack
        ? [{ packId: '7', name: 'TEST 换装素材包', videoCount: 3, category: 'TEST', templateNumber: 1 }]
        : [];
      return json({ items, total: items.length, nextCursor: null });
    }
    if (url.endsWith('/v2/video-generation/batches') && init?.method === 'POST') {
      return json({ id: 'batch-new', workflowId: 'motion-sol16', workflowVersion: 1, mode: 'live', status: 'PLANNED', total: 4, counts: { PLANNED: 4 } });
    }
    if (url.includes('/estimate') && init?.method === 'POST') {
      return json({ jobCount: 4, gpuCount: 1, benchmarkSeconds: 240, estimatedSeconds: 480, estimatedCompletedAt: '2026-12-30T01:00:00Z', assumptions: ['TEST 不含开机时间'] });
    }
    if (url.includes('/start') && init?.method === 'POST') {
      return json({ id: 'batch-new', workflowId: 'motion-sol16', workflowVersion: 1, mode: 'live', status: 'ACTIVE', total: 4, counts: { PLANNED: 4 } });
    }
    if (url.includes('/skus')) {
      return json({ items: [{ skuName: 'TEST_GPU', maxGpuCount: 1, vmSize: 'TEST 32GB', price: null }], note: 'TEST 不代表实时库存' });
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
    if (url.includes('/v2/video-qc/jobs/') && url.includes('/preview')) {
      return json({ source: '/TEST_original.webm', video: '/TEST_repaired.webm', proof: '/TEST_proof.png' });
    }
    if (url.includes('/v2/video-qc/dashboard')) {
      return json(options.qcDashboard ?? { jobs: [], nodes: [], counts: {}, states: {}, quality: {}, total: 0 });
    }
    if (url.includes('/v2/video-generation/providers')) {
      return json({ items: options.liveDispatch ? [{ id: 'aigate-test', provider: 'aigate', enabled: true, concurrency: 1, defaultWorkflows: ['motion-sol16@1'], config: { areaName: '华东一区' } }] : [] });
    }
    if (url.includes('/v2/video-generation/workflows')) return json({ items: [] });
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function renderPage() {
  return render(<><OutfitVideo bootstrap={bootstrap} /><Toast.Provider /></>);
}

function stubDialog() {
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', {
    configurable: true, writable: true,
    value: function (this: HTMLDialogElement) { this.setAttribute('open', ''); },
  });
  Object.defineProperty(HTMLDialogElement.prototype, 'close', {
    configurable: true, writable: true,
    value: function (this: HTMLDialogElement) { this.removeAttribute('open'); },
  });
}

async function openStepTwo(user: ReturnType<typeof userEvent.setup>) {
  await screen.findByLabelText('选择 黑色西装');
  const next = screen.getByRole('button', { name: /下一步：选择参考视频/ });
  await waitFor(() => expect(next).toBeEnabled());
  await user.click(next);
}

async function openStepThree(user: ReturnType<typeof userEvent.setup>) {
  const next = await screen.findByRole('button', { name: /下一步：生成视频/ });
  await waitFor(() => expect(next).toBeEnabled());
  await user.click(next);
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
  cleanup();
  toastQueue.clear();
  Upload.instances = [];
  vi.unstubAllGlobals();
  history.replaceState(null, '', '/');
  for (const [name, value] of [['showModal', nativeShowModal], ['close', nativeDialogClose]] as const) {
    if (value) Object.defineProperty(HTMLDialogElement.prototype, name, { configurable: true, writable: true, value });
    else Reflect.deleteProperty(HTMLDialogElement.prototype, name);
  }
});

it('supports additive mouse drag selection without a phantom click', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch();
  renderPage();
  const suit = await screen.findByLabelText('选择 黑色西装');
  await waitFor(() => expect(screen.getAllByRole('checkbox', { checked: true })).toHaveLength(2), { timeout: 3000 });
  const { grid, positions } = mockRects();
  const start = positions.get('suit')!;
  const end = positions.get('sport')!;

  fireEvent.pointerDown(suit, { pointerId: 1, pointerType: 'mouse', button: 0, clientX: start.x + 45, clientY: start.y + 45 });
  fireEvent.pointerMove(grid, { pointerId: 1, pointerType: 'mouse', clientX: end.x + 45, clientY: end.y + 45 });
  fireEvent.pointerUp(grid, { pointerId: 1, pointerType: 'mouse', clientX: end.x + 45, clientY: end.y + 45 });

  await waitFor(() => expect(screen.getAllByRole('checkbox', { checked: true })).toHaveLength(8), { timeout: 3000 });
  await user.click(suit);
  await waitFor(() => expect(screen.getAllByRole('checkbox', { checked: true })).toHaveLength(7), { timeout: 3000 });
});

it('walks through the three create steps with a node progress bar', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch();
  renderPage();
  await screen.findByLabelText('选择 黑色西装');
  const steps = screen.getByRole('list', { name: '创建生成步骤' });
  expect(within(steps).getByRole('button', { name: /上传服装图片/ })).toHaveAttribute('aria-current', 'step');
  const workspace = screen.getByRole('navigation', { name: '换装视频工作区' });
  expect(within(workspace).getByRole('link', { name: /创建生成/ })).toHaveAttribute('aria-current', 'page');
  expect(within(workspace).getByRole('link', { name: /生成管理/ })).not.toHaveAttribute('aria-current');

  await openStepTwo(user);
  expect(within(steps).getByRole('button', { name: /选择参考视频/ })).toHaveAttribute('aria-current', 'step');
  expect(within(steps).getByRole('button', { name: /上传服装图片/ })).not.toHaveAttribute('aria-current');
  expect(screen.queryByLabelText('选择 黑色西装')).not.toBeInTheDocument();

  await openStepThree(user);
  expect(within(steps).getByRole('button', { name: /生成视频/ })).toHaveAttribute('aria-current', 'step');
  expect(await screen.findByText('GPU 调度计划')).toBeVisible();

  await user.click(screen.getByRole('button', { name: '上一步' }));
  expect(within(steps).getByRole('button', { name: /选择参考视频/ })).toHaveAttribute('aria-current', 'step');
});

it('initializes the reference sequence from video assets', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch();
  renderPage();
  await openStepTwo(user);
  const sequence = await screen.findByRole('list', { name: '本批视频序列' });

  expect(await within(sequence).findByText('参考视频 1')).toBeVisible();
  expect(await within(sequence).findByText('参考视频 2')).toBeVisible();
  expect(within(sequence).queryByText('薄荷绿衬衫')).not.toBeInTheDocument();
});

it('previews folder videos with left and right arrows without entering and enlarges the video on click', async () => {
  stubDialog();
  const user = userEvent.setup({ delay: null });
  mockFetch({ withPack: true });
  renderPage();
  await openStepTwo(user);

  const folder = await screen.findByRole('article', { name: '文件夹 TEST 换装素材包' });
  expect(await within(folder).findByText('模板视频 A')).toBeVisible();
  await user.click(within(folder).getByRole('button', { name: 'TEST 换装素材包 下一个视频' }));
  expect(within(folder).getByText('模板视频 B')).toBeVisible();
  expect(within(folder).getByText('2 / 3')).toBeVisible();
  await user.click(within(folder).getByRole('button', { name: 'TEST 换装素材包 上一个视频' }));
  expect(within(folder).getByText('模板视频 A')).toBeVisible();

  await user.click(within(folder).getByRole('button', { name: '放大播放 模板视频 A' }));
  const dialog = await screen.findByRole('dialog', { name: '模板视频 A' });
  const player = within(dialog).getByLabelText('播放 模板视频 A');
  expect(player.tagName).toBe('VIDEO');
  expect(player).toHaveAttribute('controls');
  expect(player).toHaveAttribute('src', '/TEST/pack-1.mp4');
  await user.click(within(dialog).getByRole('button', { name: '加入本批视频' }));
  expect(within(dialog).getByRole('button', { name: '移出本批视频' })).toBeVisible();
  await user.click(within(dialog).getByRole('button', { name: '完成' }));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

it('enters a folder, switches videos and selects one into the batch sequence', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch({ withPack: true });
  renderPage();
  await openStepTwo(user);

  const folder = await screen.findByRole('article', { name: '文件夹 TEST 换装素材包' });
  await within(folder).findByText('模板视频 A');
  await user.click(within(folder).getByRole('button', { name: '进入文件夹' }));

  expect(await screen.findByRole('button', { name: '放大播放 模板视频 A' })).toBeVisible();
  await user.click(screen.getByRole('button', { name: '下一个视频' }));
  expect(screen.getByText('第 2 / 3 段')).toBeVisible();
  expect(screen.getByRole('button', { name: '放大播放 模板视频 B' })).toBeVisible();

  const strip = screen.getByRole('list', { name: '文件夹内视频缩略图' });
  await user.click(within(strip).getByRole('checkbox', { name: '选择 模板视频 C' }));
  const sequence = screen.getByRole('list', { name: '本批视频序列' });
  expect(await within(sequence).findByText('模板视频 C')).toBeVisible();
  expect(within(sequence).queryByText('模板视频 A')).not.toBeInTheDocument();
});

it('filters the full reference video catalog in the virtual folder after query', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch({ manyVideos: true });
  renderPage();
  await openStepTwo(user);

  const folder = await screen.findByRole('article', { name: '文件夹 全部参考视频' });
  expect(await within(folder).findByText('参考视频 1')).toBeVisible();
  await user.click(within(folder).getByRole('button', { name: '全部参考视频 下一个视频' }));
  expect(within(folder).getByText('参考视频 2')).toBeVisible();

  await user.click(within(folder).getByRole('button', { name: '进入文件夹' }));
  const search = await screen.findByRole('textbox', { name: '搜索参考视频' });
  const strip = await screen.findByRole('list', { name: '文件夹内视频缩略图' });
  await user.type(search, '参考视频 26');
  expect(within(strip).getByRole('checkbox', { name: '选择 参考视频 13' })).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '查询' }));
  expect(await within(strip).findByRole('checkbox', { name: '选择 参考视频 26' })).toBeVisible();
  expect(within(strip).queryByRole('checkbox', { name: '选择 参考视频 13' })).not.toBeInTheDocument();
});

it('batch uploads garment images into the library and selects them', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch({ uploadedAsset: mediaAsset('900', '新上传服装', 'image') });
  vi.stubGlobal('XMLHttpRequest', Upload);
  renderPage();
  await screen.findByLabelText('选择 黑色西装');
  const input = screen.getByLabelText('选择要上传的服装图片');
  fireEvent.change(input, { target: { files: [
    new File(['TEST first'], '第一件.png', { type: 'image/png' }),
    new File(['TEST second'], '第二件.jpg', { type: 'image/jpeg' }),
  ] } });

  await waitFor(() => expect(Upload.instances).toHaveLength(1));
  await act(async () => { Upload.instances[0]!.onload?.(); });
  await waitFor(() => expect(Upload.instances).toHaveLength(2));
  await act(async () => { Upload.instances[1]!.onload?.(); });

  expect(await screen.findByText('已上传 2 张服装图片')).toBeVisible();
  expect(screen.getAllByText('已入库并选中')).toHaveLength(2);
  expect(screen.getByRole('checkbox', { name: '选择 新上传服装' })).toBeChecked();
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

it('saves a batch, estimates GPU time and starts with explicit paid confirmation', async () => {
  stubDialog();
  const user = userEvent.setup({ delay: null });
  const fetchMock = mockFetch({ liveDispatch: true });
  renderPage();
  await openStepTwo(user);
  await openStepThree(user);

  await user.click(screen.getByRole('button', { name: /保存生成计划/ }));
  expect(await screen.findByRole('dialog', { name: '确认批次派发' }, { timeout: 3000 })).toBeVisible();
  const createCall = fetchMock.mock.calls.find(([url, init]) => url.endsWith('/v2/video-generation/batches') && init?.method === 'POST');
  expect(JSON.parse(String(createCall?.[1]?.body)).items).toHaveLength(4);

  expect(await screen.findByRole('option', { name: '智算云扉 · aigate-test' })).toBeVisible();
  await user.click(screen.getByRole('button', { name: '查询 SKU' }));
  expect(await screen.findByRole('option', { name: 'TEST_GPU' })).toBeVisible();
  await user.click(screen.getByRole('button', { name: '计算预计时间' }));
  expect(await screen.findByText('480 秒')).toBeVisible();
  await user.click(screen.getByRole('checkbox', { name: /我了解本次启动/ }));
  await user.click(screen.getByRole('button', { name: '确认启动' }));

  await waitFor(() => expect(window.location.hash).toBe('#generation'));
  const startCall = fetchMock.mock.calls.find(([url, init]) => url.includes('/start') && init?.method === 'POST');
  expect(JSON.parse(String(startCall?.[1]?.body))).toMatchObject({
    providerProfileId: 'aigate-test', skuName: 'TEST_GPU', gpuCount: 1, confirmPaid: true,
  });
});

it('seeks the original video to the incident timestamp and plays it', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch({
    qcDashboard: {
      jobs: [{
        jobId: 'qc-1', name: 'generated-final.mp4', nodeId: 'node-1', target: null,
        state: 'done', expired: false, attempts: 1, created: '2026-12-30T00:00:00Z',
        result: {
          initial: '可修复', final: '通过', reason: '机器检查完成', seconds: 12, version: 'qc-outfit-v3', retained: 12, rechecked: true,
          incidents: [{ start: 3, end: 6, reason: 'TEST 异常' }],
        },
      }],
      nodes: [], counts: { 通过: 1 }, states: { done: 1 }, quality: {}, total: 1,
    },
  });
  history.replaceState(null, '', '#quality');
  renderPage();

  await user.click(await screen.findByText('证据与异常'));
  const video = await screen.findByLabelText('generated-final.mp4 原片') as HTMLVideoElement;
  video.currentTime = 15;
  const play = vi.spyOn(video, 'play').mockResolvedValue(undefined);
  await user.click(screen.getByRole('button', { name: '3–6 秒 · TEST 异常' }));

  expect(video.currentTime).toBe(2.5);
  expect(play).toHaveBeenCalledTimes(1);
});

it('blocks saving and explains when no AIGate profile is enabled', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch();
  renderPage();
  await openStepTwo(user);
  await openStepThree(user);

  expect(await screen.findByText('未配置智算云扉，无法保存生成计划')).toBeVisible();
  expect(screen.getByRole('button', { name: /保存生成计划/ })).toBeDisabled();
});

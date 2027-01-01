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
const extraImages = Array.from({ length: 18 }, (_, index) =>
  mediaAsset(String(1001 + index), `补充服装 ${index + 1}`, 'image'));
const manyImages = [...assets, ...extraImages];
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
  videosTotal?: number;
  manyImages?: boolean;
  emptyPack?: boolean;
  workflows?: Record<string, unknown>[];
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
      const parsed = new URL(url, 'http://test');
      if (parsed.searchParams.get('kind') === 'video') {
        const items = options.manyVideos ? manyVideos : videos;
        return json({ items, total: options.videosTotal ?? items.length, limit: 24, offset: 0, nextCursor: null });
      }
      if (options.manyImages) {
        const keyword = (parsed.searchParams.get('keyword') ?? '').trim().toLowerCase();
        const limit = Number(parsed.searchParams.get('limit') ?? 24);
        const offset = Number(parsed.searchParams.get('offset') ?? 0);
        const pool = keyword
          ? manyImages.filter((item) => `${String(item.filename)} ${Array.isArray(item.tags) ? item.tags.map(String).join(' ') : ''}`.toLowerCase().includes(keyword))
          : manyImages;
        return json({ items: pool.slice(offset, offset + limit), total: pool.length, limit, offset, nextCursor: null });
      }
      return json({ items: assets, total: assets.length, limit: 24, offset: 0, nextCursor: null });
    }
    if (url.includes('/v2/media/packs/7/videos')) {
      return json({ items: packVideos.map((asset, index) => ({ position: index + 1, asset })), total: packVideos.length });
    }
    if (url.includes('/v2/media/packs/8/videos')) {
      return json({ items: [], total: 0 });
    }
    if (url.includes('/v2/media/packs')) {
      const items = [
        ...(options.withPack ? [{ packId: '7', name: 'TEST 换装素材包', videoCount: 3, category: 'TEST', templateNumber: 1 }] : []),
        ...(options.emptyPack ? [{ packId: '8', name: '空素材包', videoCount: 0, category: 'TEST', templateNumber: 2 }] : []),
      ];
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
    if (url.includes('/v2/video-generation/workflows')) return json({ items: options.workflows ?? [] });
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function renderPage(pageBootstrap: PageProps['bootstrap'] = bootstrap) {
  return render(<><OutfitVideo bootstrap={pageBootstrap} /><Toast.Provider /></>);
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

type User = ReturnType<typeof userEvent.setup>;
const defaultImages = ['黑色西装', '薄荷绿衬衫'];
const defaultVideos = ['参考视频 1', '参考视频 2'];

async function selectImages(user: User, imageNames: string[] = defaultImages) {
  for (const name of imageNames) {
    const box = await screen.findByRole('checkbox', { name: `选择 ${name}` });
    await user.click(box);
    await waitFor(() => expect(screen.getByRole('checkbox', { name: `选择 ${name}` })).toBeChecked());
  }
}

async function openStepTwo(user: User, imageNames: string[] = defaultImages) {
  await screen.findByLabelText('选择 黑色西装');
  await selectImages(user, imageNames);
  const next = screen.getByRole('button', { name: /下一步：选择参考视频/ });
  await waitFor(() => expect(next).toBeEnabled());
  await user.click(next);
  await screen.findByRole('article', { name: '文件夹 全部参考视频' });
}

async function enterFolder(user: User, name: string, firstVideo: string) {
  const folder = await screen.findByRole('article', { name: `文件夹 ${name}` });
  await within(folder).findByText(firstVideo);
  await user.click(within(folder).getByRole('button', { name: '进入文件夹' }));
}

async function enterAllFolderAndSelectVideos(user: User, videoNames: string[] = defaultVideos) {
  await enterFolder(user, '全部参考视频', '参考视频 1');
  await screen.findByRole('textbox', { name: '搜索参考视频' });
  const strip = await screen.findByRole('list', { name: '文件夹内视频缩略图' });
  for (const name of videoNames) {
    const box = await within(strip).findByRole('checkbox', { name: `选择 ${name}` });
    await user.click(box);
    await waitFor(() => expect(within(strip).getByRole('checkbox', { name: `选择 ${name}` })).toBeChecked());
  }
}

async function nextToStepThree(user: User) {
  const next = await screen.findByRole('button', { name: /下一步：生成视频/ });
  await waitFor(() => expect(next).toBeEnabled());
  await user.click(next);
  await screen.findByRole('heading', { name: /确认生成计划/ });
}

async function openStepThree(user: User, options: { images?: string[]; videos?: string[] } = {}) {
  await openStepTwo(user, options.images ?? defaultImages);
  await enterAllFolderAndSelectVideos(user, options.videos ?? defaultVideos);
  await nextToStepThree(user);
}

async function enterPackFolder(user: User, name = 'TEST 换装素材包', firstVideo = '模板视频 A') {
  await enterFolder(user, name, firstVideo);
  await screen.findByRole('button', { name: `放大播放 ${firstVideo}` });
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
  await screen.findByLabelText('选择 黑色西装');
  expect(screen.queryAllByRole('checkbox', { checked: true })).toHaveLength(0);
  const { grid, positions } = mockRects();
  const suit = screen.getByRole('checkbox', { name: '选择 黑色西装' });
  const start = positions.get('suit')!;
  const end = positions.get('sport')!;

  fireEvent.pointerDown(suit, { pointerId: 1, pointerType: 'mouse', button: 0, clientX: start.x + 45, clientY: start.y + 45 });
  fireEvent.pointerMove(grid, { pointerId: 1, pointerType: 'mouse', clientX: end.x + 45, clientY: end.y + 45 });
  fireEvent.pointerUp(grid, { pointerId: 1, pointerType: 'mouse', clientX: end.x + 45, clientY: end.y + 45 });

  await waitFor(() => expect(screen.getAllByRole('checkbox', { checked: true })).toHaveLength(6), { timeout: 3000 });
  await user.click(suit);
  await waitFor(() => expect(screen.getAllByRole('checkbox', { checked: true })).toHaveLength(5), { timeout: 3000 });
});

it('removes selected images when a mouse drag starts from a selected card', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch();
  renderPage();
  await screen.findByLabelText('选择 黑色西装');
  await user.click(screen.getByRole('checkbox', { name: '选择 黑色西装' }));
  await user.click(screen.getByRole('checkbox', { name: '选择 印花T恤' }));
  await user.click(screen.getByRole('checkbox', { name: '选择 米色针织开衫' }));
  await waitFor(() => expect(screen.getAllByRole('checkbox', { checked: true })).toHaveLength(3));
  const { grid, positions } = mockRects();
  const suit = screen.getByRole('checkbox', { name: '选择 黑色西装' });
  const start = positions.get('suit')!;
  const end = positions.get('cardigan')!;

  fireEvent.pointerDown(suit, { pointerId: 1, pointerType: 'mouse', button: 0, clientX: start.x + 45, clientY: start.y + 45 });
  fireEvent.pointerMove(grid, { pointerId: 1, pointerType: 'mouse', clientX: end.x + 45, clientY: end.y + 45 });
  fireEvent.pointerUp(grid, { pointerId: 1, pointerType: 'mouse', clientX: end.x + 45, clientY: end.y + 45 });

  await waitFor(() => expect(screen.queryAllByRole('checkbox', { checked: true })).toHaveLength(0), { timeout: 3000 });
  expect(screen.getByRole('checkbox', { name: '选择 黑色西装' })).not.toBeChecked();
  expect(screen.getByRole('checkbox', { name: '选择 印花T恤' })).not.toBeChecked();
  expect(screen.getByRole('checkbox', { name: '选择 米色针织开衫' })).not.toBeChecked();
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

  await enterAllFolderAndSelectVideos(user);
  await nextToStepThree(user);
  expect(within(steps).getByRole('button', { name: /生成视频/ })).toHaveAttribute('aria-current', 'step');
  expect(await screen.findByRole('heading', { name: /确认生成计划/ })).toBeVisible();
  expect(screen.queryByText('GPU 调度计划')).not.toBeInTheDocument();

  await user.click(screen.getByRole('button', { name: '上一步' }));
  expect(within(steps).getByRole('button', { name: /选择参考视频/ })).toHaveAttribute('aria-current', 'step');
});

it('does not preselect any garment images or reference videos', async () => {
  mockFetch();
  renderPage();
  await screen.findByLabelText('选择 黑色西装');
  expect(screen.queryAllByRole('checkbox', { checked: true })).toHaveLength(0);
  const next = screen.getByRole('button', { name: /下一步：选择参考视频/ });
  expect(next).toBeDisabled();
  expect(screen.getByText('请至少选择 1 张服装图')).toBeVisible();
});

it('starts the reference video step without any selected video', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch();
  renderPage();
  await openStepTwo(user);
  expect(await screen.findByText('请至少选择 1 段参考视频')).toBeVisible();
  expect(screen.queryByRole('list', { name: '本批视频序列' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '下一步：生成视频' })).toBeDisabled();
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

  const toast = await screen.findByText('已上传 2 张服装图片：第一件.png、第二件.jpg');
  expect(toast).toBeVisible();
  expect(toast.closest('[data-slot="toast"]')).toHaveTextContent('已自动加入并选入本批服装图片');
  expect(screen.getAllByText('已入库并选中')).toHaveLength(2);
  expect(await screen.findByRole('checkbox', { name: '选择 新上传服装' })).toBeChecked();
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

it('saves a batch, automatically estimates GPU time and starts with explicit paid confirmation', async () => {
  stubDialog();
  const user = userEvent.setup({ delay: null });
  const fetchMock = mockFetch({ liveDispatch: true });
  renderPage();
  await openStepThree(user);

  await user.click(screen.getByRole('button', { name: /保存生成计划/ }));
  const dialog = await screen.findByRole('dialog', { name: '确认批次派发' }, { timeout: 3000 });
  expect(dialog).toBeVisible();
  const createCall = fetchMock.mock.calls.find(([url, init]) => url.endsWith('/v2/video-generation/batches') && init?.method === 'POST');
  expect(JSON.parse(String(createCall?.[1]?.body)).items).toHaveLength(4);
  expect(within(dialog).queryByText(/motion-sol16@1/)).not.toBeInTheDocument();
  expect(within(dialog).queryByText(/batch-new/)).not.toBeInTheDocument();
  expect(within(dialog).getByText('待派发 · 4 个任务 · 换装视频生成（第 1 版）')).toBeVisible();

  expect(await screen.findByRole('option', { name: '智算云扉' })).toBeVisible();
  expect(screen.queryByRole('option', { name: '智算云扉 · aigate-test' })).not.toBeInTheDocument();
  expect(await screen.findByRole('option', { name: 'TEST_GPU' })).toBeVisible();
  expect(screen.queryByRole('button', { name: '计算预计时间' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '刷新可选规格' })).toBeVisible();
  expect(await screen.findByText('约 8 分钟')).toBeVisible();
  expect(screen.getByText('4 个任务 · 1 卡 · 单任务基准 约 4 分钟')).toBeVisible();
  expect(screen.queryByText('480 秒')).not.toBeInTheDocument();

  const startButton = screen.getByRole('button', { name: '确认启动' });
  expect(startButton).toBeDisabled();
  expect(fetchMock.mock.calls.some(([url, init]) => String(url).includes('/start') && init?.method === 'POST')).toBe(false);
  await user.click(screen.getByRole('checkbox', { name: /我了解本次启动/ }));
  expect(screen.getByRole('button', { name: '确认启动' })).toBeEnabled();
  await user.click(screen.getByRole('button', { name: '确认启动' }));

  await waitFor(() => expect(window.location.hash).toBe('#generation'));
  const startCall = fetchMock.mock.calls.find(([url, init]) => String(url).includes('/start') && init?.method === 'POST');
  expect(JSON.parse(String(startCall?.[1]?.body))).toMatchObject({
    providerProfileId: 'aigate-test', skuName: 'TEST_GPU', gpuCount: 1, confirmPaid: true,
  });
});


it('keeps a retry button when editing the area clears the automatic estimate', async () => {
  stubDialog();
  const user = userEvent.setup({ delay: null });
  mockFetch({ liveDispatch: true });
  renderPage();
  await openStepThree(user);

  await user.click(screen.getByRole('button', { name: /保存生成计划/ }));
  const dialog = await screen.findByRole('dialog', { name: '确认批次派发' }, { timeout: 3000 });
  expect(await within(dialog).findByText('约 8 分钟')).toBeVisible();

  const area = within(dialog).getByRole('textbox', { name: '区域' });
  await user.clear(area);
  await user.type(area, '华南');
  expect(within(dialog).queryByText('约 8 分钟')).not.toBeInTheDocument();
  expect(within(dialog).getByRole('button', { name: '确认启动' })).toBeDisabled();

  await user.click(within(dialog).getByRole('button', { name: '重新计算预计时间' }));
  expect(await within(dialog).findByText('约 8 分钟')).toBeVisible();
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
  await openStepThree(user);

  expect(await screen.findByText('未配置智算云扉，无法保存生成计划')).toBeVisible();
  expect(screen.getByRole('button', { name: /保存生成计划/ })).toBeDisabled();
});

function batchCreateCalls(fetchMock: ReturnType<typeof mockFetch>) {
  return fetchMock.mock.calls.filter(([url, init]) => String(url).endsWith('/v2/video-generation/batches') && init?.method === 'POST');
}

it('shows the confirmation plan with readable copy and picked materials', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch();
  renderPage();
  await openStepThree(user);

  expect(await screen.findByRole('heading', { name: /确认生成计划/ })).toBeVisible();
  expect(screen.getByText('待保存')).toBeVisible();
  expect(screen.getByText('按当前选择将生成的任务数')).toBeVisible();
  expect(screen.getByText('2 张服装图 × 2 段参考视频')).toBeVisible();
  expect(await screen.findByText('未注册换装视频生成工作流')).toBeVisible();
  expect(screen.getByText('尚未保存')).toBeVisible();

  const pickedImages = screen.getByRole('list', { name: '已选服装图片' });
  expect(within(pickedImages).getAllByRole('listitem')).toHaveLength(2);
  expect(within(pickedImages).getByText('黑色西装')).toBeVisible();
  expect(within(pickedImages).getByText('薄荷绿衬衫')).toBeVisible();
  const pickedVideos = screen.getByRole('list', { name: '已选参考视频' });
  expect(within(pickedVideos).getAllByRole('listitem')).toHaveLength(2);
  expect(within(pickedVideos).getByText('参考视频 1')).toBeVisible();
  expect(within(pickedVideos).getByText('参考视频 2')).toBeVisible();

  expect(screen.queryByText('GPU 调度计划')).not.toBeInTheDocument();
  expect(screen.queryByText('服务端返回的任务数')).not.toBeInTheDocument();
  expect(screen.queryByText('PLANNED')).not.toBeInTheDocument();
  expect(screen.queryByText('motion-sol16@1')).not.toBeInTheDocument();
});

it('renders readable workflow output specs on step three', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch({
    liveDispatch: true,
    workflows: [{
      key: 'motion-sol16@1', workflowId: 'motion-sol16', workflowVersion: 1, providers: ['aigate'],
      outputSpec: { width: 720, height: 1280, fps: 24, frames: 360, seconds: 15, codec: 'h264', audio: 'silent' },
      benchmarkSeconds: 233.53,
    }],
  });
  renderPage();
  await openStepThree(user);

  expect(await screen.findByText('分辨率 720×1280')).toBeVisible();
  expect(screen.getByText('帧率 24 fps')).toBeVisible();
  expect(screen.getByText('时长 15 秒')).toBeVisible();
  expect(screen.getByText('编码 H.264')).toBeVisible();
  expect(screen.getByText('无音频')).toBeVisible();
  expect(screen.getByText('换装视频生成（第 1 版）')).toBeVisible();
  expect(screen.queryByText(/width:/)).not.toBeInTheDocument();
  expect(screen.queryByText(/durationSeconds/)).not.toBeInTheDocument();
  expect(screen.queryByText(/fps:/)).not.toBeInTheDocument();
});

it('keeps a saved plan pending after closing the dispatch dialog and reopens it for dispatch', async () => {
  stubDialog();
  const user = userEvent.setup({ delay: null });
  const fetchMock = mockFetch({ liveDispatch: true });
  renderPage();
  await openStepThree(user);

  await user.click(screen.getByRole('button', { name: /保存生成计划/ }));
  const dialog = await screen.findByRole('dialog', { name: '确认批次派发' }, { timeout: 3000 });
  expect(within(dialog).getByText('待派发 · 4 个任务 · 换装视频生成（第 1 版）')).toBeVisible();
  expect(screen.getByText('待派发 · 4 个任务')).toBeVisible();
  expect(screen.queryByRole('button', { name: /保存生成计划/ })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '继续派发' })).toBeVisible();

  await screen.findByText('约 8 分钟');
  const later = within(dialog).getByRole('button', { name: '稍后派发' });
  await waitFor(() => expect(later).toBeEnabled());
  await user.click(later);
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '确认批次派发' })).not.toBeInTheDocument());
  expect(screen.getByText('待派发 · 4 个任务')).toBeVisible();
  expect(screen.getByText('关闭窗口不会取消这条计划；可在“生成管理”或这里继续派发。')).toBeVisible();
  expect(screen.queryByRole('button', { name: /保存生成计划/ })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '继续派发' })).toBeVisible();

  await user.click(screen.getByRole('button', { name: '继续派发' }));
  expect(await screen.findByRole('dialog', { name: '确认批次派发' })).toBeVisible();
  expect(batchCreateCalls(fetchMock)).toHaveLength(1);
});

it('keeps the previous pending batch and creates a new request id after changing selection', async () => {
  stubDialog();
  const user = userEvent.setup({ delay: null });
  const fetchMock = mockFetch({ liveDispatch: true });
  renderPage();
  await openStepThree(user);

  await user.click(screen.getByRole('button', { name: /保存生成计划/ }));
  const dialog = await screen.findByRole('dialog', { name: '确认批次派发' }, { timeout: 3000 });
  await screen.findByText('约 8 分钟');
  const later = within(dialog).getByRole('button', { name: '稍后派发' });
  await waitFor(() => expect(later).toBeEnabled());
  await user.click(later);
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '确认批次派发' })).not.toBeInTheDocument());

  await user.click(screen.getByRole('button', { name: '上一步' }));
  const sequence = await screen.findByRole('list', { name: '本批视频序列' });
  await user.click(within(within(sequence).getAllByRole('listitem')[0]!).getByRole('button', { name: '移除' }));
  await waitFor(() => expect(within(screen.getByRole('list', { name: '本批视频序列' })).getAllByRole('listitem')).toHaveLength(1));
  await nextToStepThree(user);

  expect(await screen.findByText('已修改所选素材，需要重新保存生成计划。上一条待派发批次保留在“生成管理”，下次保存会创建新批次。')).toBeVisible();
  expect(screen.getByText('待保存')).toBeVisible();
  expect(screen.queryByText('待派发 · 4 个任务')).not.toBeInTheDocument();

  await user.click(screen.getByRole('button', { name: /保存生成计划/ }));
  await waitFor(() => expect(batchCreateCalls(fetchMock)).toHaveLength(2));
  const bodies = batchCreateCalls(fetchMock).map(([, init]) => JSON.parse(String(init?.body)) as { requestId: string; items: unknown[] });
  expect(bodies[0]!.requestId).not.toBe(bodies[1]!.requestId);
  expect(bodies[1]!.items).toHaveLength(2);
});

it('confirms before adding a whole folder and keeps the folder order', async () => {
  stubDialog();
  const user = userEvent.setup({ delay: null });
  mockFetch({ withPack: true });
  renderPage();
  await openStepTwo(user, ['黑色西装']);
  await enterPackFolder(user);
  const strip = await screen.findByRole('list', { name: '文件夹内视频缩略图' });
  await user.click(within(strip).getByRole('checkbox', { name: '选择 模板视频 C' }));
  expect(await within(screen.getByRole('list', { name: '本批视频序列' })).findByText('模板视频 C')).toBeVisible();

  await user.click(screen.getByRole('button', { name: '整包加入' }));
  const dialog = await screen.findByRole('dialog', { name: '整包加入「TEST 换装素材包」？' });
  expect(within(dialog).getByText('将加入 3 段（其中 1 段已在本批）· 按 1 张图将生成 3 个任务')).toBeVisible();
  expect(within(dialog).getByText('确认后会移除该文件夹已在本批的视频，再按文件夹内顺序追加到本批序列末尾。')).toBeVisible();
  await user.click(within(dialog).getByRole('button', { name: '取消' }));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '整包加入「TEST 换装素材包」？' })).not.toBeInTheDocument());
  const unchanged = screen.getByRole('list', { name: '本批视频序列' });
  expect(within(unchanged).getAllByRole('listitem')).toHaveLength(1);
  expect(within(unchanged).getByText('模板视频 C')).toBeVisible();
  expect(within(unchanged).queryByText('模板视频 A')).not.toBeInTheDocument();

  await user.click(screen.getByRole('button', { name: '整包加入' }));
  const confirm = await screen.findByRole('dialog', { name: '整包加入「TEST 换装素材包」？' });
  await user.click(within(confirm).getByRole('button', { name: '确认加入' }));
  await waitFor(() => expect(within(screen.getByRole('list', { name: '本批视频序列' })).getAllByRole('listitem')).toHaveLength(3));
  const ordered = screen.getByRole('list', { name: '本批视频序列' });
  expect(within(ordered).getAllByRole('listitem').map((row) => row.querySelector('strong')?.textContent))
    .toEqual(['模板视频 A', '模板视频 B', '模板视频 C']);
  const toast = await screen.findByText('已整包加入「TEST 换装素材包」');
  expect(toast).toBeVisible();
  expect(toast.closest('[data-slot="toast"]')).toHaveTextContent('共 3 段 · 按 1 张图将生成 3 个任务');
  expect(screen.queryByText(/重复视频已按资产 ID 去重/)).not.toBeInTheDocument();
});

it('keeps pack video names after going back and returning to the video step', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch({ withPack: true });
  renderPage();
  await openStepTwo(user, ['黑色西装']);
  await enterPackFolder(user);
  const strip = await screen.findByRole('list', { name: '文件夹内视频缩略图' });
  await user.click(await within(strip).findByRole('checkbox', { name: '选择 模板视频 A' }));
  await waitFor(() => expect(within(strip).getByRole('checkbox', { name: '选择 模板视频 A' })).toBeChecked());

  await user.click(screen.getByRole('button', { name: '上一步' }));
  expect(await screen.findByRole('checkbox', { name: '选择 黑色西装' })).toBeChecked();
  await user.click(screen.getByRole('button', { name: /下一步：选择参考视频/ }));
  const sequence = await screen.findByRole('list', { name: '本批视频序列' });
  expect(await within(sequence).findByText('模板视频 A')).toBeVisible();
  expect(within(sequence).queryByText('视频资产 201')).not.toBeInTheDocument();

  await nextToStepThree(user);
  const pickedVideos = screen.getByRole('list', { name: '已选参考视频' });
  expect(within(pickedVideos).getByText('模板视频 A')).toBeVisible();
  expect(within(pickedVideos).queryByText('视频资产 201')).not.toBeInTheDocument();
  expect(within(screen.getByRole('list', { name: '已选服装图片' })).getByText('黑色西装')).toBeVisible();
});

it('confirms before clearing all selected reference videos', async () => {
  stubDialog();
  const user = userEvent.setup({ delay: null });
  mockFetch();
  renderPage();
  await openStepTwo(user);
  await enterAllFolderAndSelectVideos(user, ['参考视频 1']);
  expect(within(screen.getByRole('list', { name: '本批视频序列' })).getByText('参考视频 1')).toBeVisible();

  await user.click(screen.getByRole('button', { name: '清空已选' }));
  const dialog = await screen.findByRole('dialog', { name: '清空已选参考视频？' });
  expect(within(dialog).getByText('将移除本批已选的 1 段参考视频，不会删除公共素材。')).toBeVisible();
  await user.click(within(dialog).getByRole('button', { name: '取消' }));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '清空已选参考视频？' })).not.toBeInTheDocument());
  expect(within(screen.getByRole('list', { name: '本批视频序列' })).getByText('参考视频 1')).toBeVisible();

  await user.click(screen.getByRole('button', { name: '清空已选' }));
  const confirm = await screen.findByRole('dialog', { name: '清空已选参考视频？' });
  await user.click(within(confirm).getByRole('button', { name: '确认清空' }));
  await waitFor(() => expect(screen.queryByRole('list', { name: '本批视频序列' })).not.toBeInTheDocument());
  expect(screen.getByText('请至少选择 1 段参考视频')).toBeVisible();
  expect(screen.getByRole('button', { name: '下一步：生成视频' })).toBeDisabled();
});

it('reports the 200-video cap on the folder card and inside the folder', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch({ videosTotal: 240 });
  renderPage();
  await openStepTwo(user);
  const folder = await screen.findByRole('article', { name: '文件夹 全部参考视频' });
  expect(await within(folder).findByText('240 段视频 · 仅显示前 3 段')).toBeVisible();
  await within(folder).findByText('参考视频 1');
  await user.click(within(folder).getByRole('button', { name: '进入文件夹' }));
  expect(await screen.findByText('3 段视频 · 仅显示前 3 段')).toBeVisible();
  expect(screen.getByText('公共视频共 240 段，仅显示前 3 段；搜索和整包加入只作用于这 3 段。')).toBeVisible();
});

it('shows a single empty state when the reference video search has no match', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch();
  renderPage();
  await openStepTwo(user);
  await enterFolder(user, '全部参考视频', '参考视频 1');
  const search = await screen.findByRole('textbox', { name: '搜索参考视频' });
  await user.type(search, '不存在');
  await user.click(screen.getByRole('button', { name: '查询' }));
  expect(await screen.findByText('没有匹配「不存在」的参考视频。')).toBeVisible();
  expect(screen.queryByText('这个文件夹还没有视频。')).not.toBeInTheDocument();
});

it('searches inside a media pack folder without leaving it', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch({ withPack: true });
  renderPage();
  await openStepTwo(user);
  await enterPackFolder(user);
  const search = await screen.findByRole('textbox', { name: '搜索参考视频' });
  await user.type(search, '模板视频 B');
  await user.click(screen.getByRole('button', { name: '查询' }));
  const strip = await screen.findByRole('list', { name: '文件夹内视频缩略图' });
  expect(await within(strip).findByRole('checkbox', { name: '选择 模板视频 B' })).toBeVisible();
  await waitFor(() => expect(within(strip).queryByRole('checkbox', { name: '选择 模板视频 A' })).not.toBeInTheDocument());
});

it('switches videos in an open folder with the keyboard except while typing', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch({ withPack: true });
  renderPage();
  await openStepTwo(user);
  await enterPackFolder(user);

  fireEvent.keyDown(document.body, { key: 'ArrowRight' });
  expect(await screen.findByRole('button', { name: '放大播放 模板视频 B' })).toBeVisible();
  expect(screen.getByText('第 2 / 3 段')).toBeVisible();

  const search = screen.getByRole('textbox', { name: '搜索参考视频' });
  search.focus();
  fireEvent.keyDown(search, { key: 'ArrowRight' });
  expect(screen.getByRole('button', { name: '放大播放 模板视频 B' })).toBeVisible();
  expect(screen.getByText('第 2 / 3 段')).toBeVisible();
  expect(screen.queryByText('第 3 / 3 段')).not.toBeInTheDocument();
});

it('disables entering an empty folder and adding all of it', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch({ emptyPack: true });
  renderPage();
  await openStepTwo(user);
  const folder = await screen.findByRole('article', { name: '文件夹 空素材包' });
  await waitFor(() => expect(within(folder).getByRole('button', { name: '进入文件夹' })).toBeDisabled());
  expect(within(folder).getByRole('button', { name: '空素材包' })).toBeDisabled();
  expect(within(folder).getByRole('button', { name: '整包加入' })).toBeDisabled();
});

it('searches garment images across pages on the server', async () => {
  const user = userEvent.setup({ delay: null });
  const fetchMock = mockFetch({ manyImages: true });
  renderPage();
  expect(await screen.findByText('共 30 张 · 第 1 页')).toBeVisible();
  const search = screen.getByRole('textbox', { name: '搜索全部服装图片' });
  await user.type(search, '黑色西装');
  await user.click(screen.getByRole('button', { name: '查询' }));
  expect(await screen.findByText(/搜索「黑色西装」共 1 张/)).toBeVisible();
  await waitFor(() => expect(screen.queryByRole('checkbox', { name: '选择 薄荷绿衬衫' })).not.toBeInTheDocument());
  expect(screen.getByRole('checkbox', { name: '选择 黑色西装' })).toBeVisible();
  expect(screen.queryByRole('checkbox', { name: '选择 补充服装 1' })).not.toBeInTheDocument();
  expect(screen.getAllByRole('checkbox')).toHaveLength(1);

  const searchCall = fetchMock.mock.calls.find(([url]) => String(url).includes('/v2/media/assets?') && String(url).includes('keyword='));
  expect(searchCall).toBeTruthy();
  const params = new URL(String(searchCall![0]), 'http://test').searchParams;
  expect(params.get('kind')).toBe('image');
  expect(params.get('keyword')).toBe('黑色西装');
  expect(params.get('offset')).toBe('0');
});

it('uploads without jumping back to the first page and refreshes the image list once', async () => {
  const user = userEvent.setup({ delay: null });
  const fetchMock = mockFetch({ manyImages: true });
  vi.stubGlobal('XMLHttpRequest', Upload);
  renderPage();
  expect(await screen.findByText('共 30 张 · 第 1 页')).toBeVisible();
  const next = screen.getByRole('button', { name: '下一页' });
  await waitFor(() => expect(next).toBeEnabled());
  await user.click(next);
  expect(await screen.findByText('共 30 张 · 第 2 页')).toBeVisible();
  expect(await screen.findByRole('checkbox', { name: '选择 补充服装 13' })).toBeVisible();

  const imageListGets = () => fetchMock.mock.calls.filter(([url, init]) => String(url).includes('/v2/media/assets?')
    && String(url).includes('kind=image') && (init?.method ?? 'GET') === 'GET');
  const before = imageListGets().length;
  const input = screen.getByLabelText('选择要上传的服装图片');
  fireEvent.change(input, { target: { files: [new File(['TEST first'], '第一件.png', { type: 'image/png' })] } });
  await waitFor(() => expect(Upload.instances).toHaveLength(1));
  await act(async () => { Upload.instances[0]!.onload?.(); });

  const toast = await screen.findByText('已上传 1 张服装图片：第一件.png');
  expect(toast).toBeVisible();
  expect(toast.closest('[data-slot="toast"]')).toHaveTextContent('已自动加入并选入本批服装图片');
  await waitFor(() => expect(imageListGets()).toHaveLength(before + 1));
  await act(async () => {});
  expect(imageListGets()).toHaveLength(before + 1);
  const calls = imageListGets();
  const latest = calls[calls.length - 1];
  const params = new URL(String(latest?.[0]), 'http://test').searchParams;
  expect(params.get('offset')).toBe('24');
  expect(screen.getByText('共 30 张 · 第 2 页')).toBeVisible();
  expect(screen.getByRole('checkbox', { name: '选择 补充服装 13' })).toBeVisible();
  expect(screen.queryByText(/第 1 页/)).not.toBeInTheDocument();
});

it('explains read-only access on step one and disables upload', async () => {
  mockFetch();
  renderPage({ ...bootstrap, roleCapabilities: { readwrite: false, admin: false } });
  await screen.findByLabelText('选择 黑色西装');
  expect(screen.getByText('当前账号为只读权限，不能上传服装图片。')).toBeVisible();
  expect(screen.getByRole('button', { name: '选择图片上传' })).toBeDisabled();
  expect(screen.getByLabelText('选择要上传的服装图片')).toBeDisabled();
});

it('keeps create wizard selections when switching between workspaces', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch();
  renderPage();
  await screen.findByLabelText('选择 黑色西装');
  await user.click(screen.getByRole('checkbox', { name: '选择 黑色西装' }));
  await waitFor(() => expect(screen.getByRole('checkbox', { name: '选择 黑色西装' })).toBeChecked());

  act(() => {
    window.location.hash = '#generation';
    window.dispatchEvent(new HashChangeEvent('hashchange'));
  });
  expect(await screen.findByRole('heading', { name: '生成批次与资源' })).toBeVisible();
  expect(screen.getByRole('link', { name: /生成管理/ })).toHaveAttribute('aria-current', 'page');

  act(() => {
    window.location.hash = '#create';
    window.dispatchEvent(new HashChangeEvent('hashchange'));
  });
  expect(await screen.findByRole('checkbox', { name: '选择 黑色西装' })).toBeChecked();
  expect(screen.getByRole('link', { name: /创建生成/ })).toHaveAttribute('aria-current', 'page');
});

it('opens the file picker from the blank upload zone without duplicate clicks', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch();
  renderPage();
  await screen.findByLabelText('选择 黑色西装');
  const input = screen.getByLabelText('选择要上传的服装图片') as HTMLInputElement;
  const open = vi.spyOn(input, 'click').mockImplementation(() => {});

  await user.click(screen.getByText('批量上传服装图片'));
  expect(open).toHaveBeenCalledTimes(1);

  await user.click(screen.getByRole('button', { name: '选择图片上传' }));
  expect(open).toHaveBeenCalledTimes(2);
});

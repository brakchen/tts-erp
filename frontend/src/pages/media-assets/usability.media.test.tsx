import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { readFileSync } from 'node:fs';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import MediaAssets from './index';

const bootstrap: PageProps['bootstrap'] = {
  rootPath: '/tts', pageId: 'media-assets', releaseId: 'TEST',
  navigation: [{ id: 'media-assets', href: '/tts/v2/pages/media-assets', group: 'TEST', label: '资产管理' }],
  roleCapabilities: { readwrite: true, admin: true },
};
const created = '2026-11-04T00:00:00Z';
const image = {
  asset_id: 2, kind: 'image', filename: 'TEST_图片.png', content_type: 'image/png', size_bytes: 3,
  description: null, tags: [], status: 'ready', failure_reason: null, uploaded_at: null,
  uploaded_by_prefix: 'TEST', created_at: created, url: 'https://minio.test/TEST_image.png', url_expires_at: null,
};
const clip = {
  asset_id: 3, kind: 'video', filename: 'TEST_视频.mp4', content_type: 'video/mp4', size_bytes: 9,
  description: null, tags: [], status: 'ready', failure_reason: null, uploaded_at: created,
  uploaded_by_prefix: 'TEST', created_at: created, url: 'https://minio.test/TEST_video.mp4', url_expires_at: null,
  duration_seconds: 65, width: 1080, height: 1920,
};
const second = { ...clip, asset_id: 5, filename: 'TEST_第二段.mp4' };
const list = (items: unknown[], total = items.length, nextCursor: string | null = null) =>
  ({ items, total, limit: 12, offset: 0, nextCursor });
const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
const params = (url: string) => new URL(url, location.origin).searchParams;
const ticket = (id: number) => ({
  asset_id: id, object_key: 'TEST_k' + id, upload_url: 'https://minio.test/TEST_k' + id,
  upload_expires_at: '2099-01-01T00:00:00Z', required_headers: { 'Content-Type': 'image/png' },
});

function apiFetch(handler: (url: string, init: RequestInit) => Promise<Response>) {
  return vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/assets/tags')) return json([]);
    if (new URL(url, window.location.origin).pathname.endsWith('/packs')) {
      return json({ items: [], total: 0, nextCursor: null });
    }
    return handler(url, init);
  });
}
type Fetcher = ReturnType<typeof apiFetch>;
const reads = (fetcher: Fetcher) => fetcher.mock.calls
  .map((call) => call[0]).filter((url) => url.includes('/assets?') && !url.includes('limit=50'));
const latest = (fetcher: Fetcher) => params(reads(fetcher).at(-1)!);

class Upload {
  static all: Upload[] = [];
  status = 200;
  upload: { onprogress?: (event: ProgressEvent) => void } = {};
  onload?: () => void;
  open = vi.fn();
  setRequestHeader = vi.fn();
  send() { Upload.all.push(this); }
  abort() {}
}

beforeEach(() => {
  history.replaceState(null, '', '/?view=all');
  let nextUrl = 0;
  Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: vi.fn(() => 'blob:TEST_local_' + ++nextUrl) });
  Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() });
});

afterEach(() => {
  toastQueue.clear();
  Upload.all.length = 0;
  history.replaceState(null, '', '/');
});

const button = (name: string | RegExp) => screen.getByRole('button', { name });
const tabs = () => within(screen.getByRole('group', { name: '资产类型' }));

it('shows the filtered total and starts over when the order changes', async () => {
  const user = userEvent.setup({ delay: null });
  const extra = { ...image, asset_id: 4, filename: 'TEST_续载.png' };
  const fetcher = apiFetch(async (url) => params(url).get('cursor') === 'TEST_next'
    ? json(list([extra], 13))
    : json(list([image, clip], 13, 'TEST_next')));
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  const heading = await screen.findByRole('heading', { name: /全部素材/ });
  await waitFor(() => expect(heading).toHaveTextContent('· 13 个'));
  await user.click(await screen.findByRole('button', { name: '加载更多' }));
  expect(await screen.findByRole('heading', { name: extra.filename })).toBeVisible();
  expect(heading).toHaveTextContent('· 13 个');
  await user.click(button(/排序/));
  await user.click(await screen.findByRole('option', { name: '名称 A→Z' }));
  await waitFor(() => {
    expect(latest(fetcher).get('sort')).toBe('filename_asc');
    expect(latest(fetcher).get('cursor')).toBe('');
  });
});

it('restores filters and order from the address bar and keeps drafts out of it', async () => {
  const user = userEvent.setup({ delay: null });
  history.replaceState(null, '', '/?view=all&keyword=TEST_seed&kind=video&sort=filename_asc');
  const fetcher = apiFetch(async () => json(list([clip], 1)));
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  expect(screen.getByLabelText('搜索素材')).toHaveValue('TEST_seed');
  await waitFor(() => {
    expect(latest(fetcher).get('keyword')).toBe('TEST_seed');
    expect(latest(fetcher).get('kind')).toBe('video');
    expect(latest(fetcher).get('sort')).toBe('filename_asc');
  });
  await user.type(screen.getByLabelText('搜索素材'), 'X');
  expect(window.location.search).toBe('?view=all&keyword=TEST_seed&kind=video&sort=filename_asc');
  await user.click(button('查询'));
  expect(window.location.search).toBe('?view=all&keyword=TEST_seedX&kind=video&sort=filename_asc');
});

it('writes tab changes into the address bar and follows the browser back button', async () => {
  const user = userEvent.setup({ delay: null });
  const fetcher = apiFetch(async (url) => params(url).get('kind') === 'video' ? json(list([clip], 1)) : json(list([image, clip], 2)));
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByRole('heading', { name: image.filename });
  await user.click(tabs().getByRole('button', { name: '视频' }));
  expect(window.location.search).toBe('?view=videos');
  await waitFor(() => expect(latest(fetcher).get('kind')).toBe('video'));
  act(() => window.history.back());
  await waitFor(() => expect(window.location.search).toBe('?view=all'));
  expect(await screen.findByRole('heading', { name: image.filename })).toBeVisible();
});

it('reuses a cached tab without requesting its first page again', async () => {
  const user = userEvent.setup({ delay: null });
  history.replaceState(null, '', '/?view=videos');
  const fetcher = apiFetch(async (url) => params(url).get('kind') === 'video'
    ? json(list([clip], 1)) : json(list([image, clip], 2)));
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByRole('heading', { name: clip.filename });
  await user.click(tabs().getByRole('button', { name: '全部素材' }));
  await screen.findByRole('heading', { name: image.filename });
  await user.click(tabs().getByRole('button', { name: '视频' }));
  expect(await screen.findByRole('heading', { name: /^视频 · / })).toBeVisible();
  expect(screen.getByRole('heading', { name: clip.filename })).toBeVisible();
  expect(screen.queryByRole('heading', { name: image.filename })).toBeNull();
  expect(reads(fetcher)).toHaveLength(2);
});

it('explains a filtered empty result and clears the filters back to the full list', async () => {
  const user = userEvent.setup({ delay: null });
  history.replaceState(null, '', '/?view=all&keyword=TEST_none');
  const fetcher = apiFetch(async (url) => params(url).get('keyword')
    ? json(list([], 0)) : json(list([image], 1)));
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  expect(await screen.findByText('没有符合条件的素材。')).toBeVisible();
  expect(screen.queryByText('素材库还没有文件。')).toBeNull();
  await user.click(button('清除筛选'));
  expect(await screen.findByRole('heading', { name: image.filename })).toBeVisible();
  expect(window.location.search).toBe('?view=all');
});

it('reports an empty library without offering to clear filters', async () => {
  vi.stubGlobal('fetch', apiFetch(async () => json(list([], 0))));
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  expect(await screen.findByText('素材库还没有文件。')).toBeVisible();
  expect(screen.queryByRole('button', { name: '清除筛选' })).toBeNull();
  expect(screen.getAllByRole('button', { name: '查询' })).toHaveLength(1);
  expect(screen.queryByRole('button', { name: '搜索' })).toBeNull();
  expect(screen.queryByRole('button', { name: '筛选' })).toBeNull();
});

it('selects videos from a cover checkbox and supports page-wide selection', async () => {
  const user = userEvent.setup({ delay: null });
  vi.stubGlobal('fetch', apiFetch(async () => json(list([image, clip, second], 3))));
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  const checkbox = await screen.findByRole('checkbox', { name: '选择 ' + clip.filename });
  expect(checkbox.closest('.media-card-cover')).not.toBeNull();
  expect(screen.queryByRole('checkbox', { name: '选择 ' + image.filename })).toBeNull();
  expect(screen.getByText('已选 0 段视频')).toBeVisible();
  await user.click(checkbox);
  expect(screen.getByText('已选 1 段视频')).toBeVisible();
  expect(document.querySelectorAll('.media-card-selected')).toHaveLength(1);
  await user.click(button('清空选择'));
  expect(screen.getByText('已选 0 段视频')).toBeVisible();
  expect(document.querySelectorAll('.media-card-selected')).toHaveLength(0);
  await user.click(button('全选本页'));
  expect(screen.getByText('已选 2 段视频')).toBeVisible();
});

it('shows upload time, duration, frame size, asset id and pack references on a card', async () => {
  const referenced = { ...clip, asset_id: 12, usedByPacks: [{ packId: 4, name: 'TEST_素材包', position: 1 }] };
  vi.stubGlobal('fetch', apiFetch(async () => json(list([referenced, image], 2))));
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  const meta = (await screen.findByText(/编号 12/)).closest('.media-card-meta') as HTMLElement;
  expect(meta).toHaveTextContent('时长 1:05');
  expect(meta).toHaveTextContent('画面 1080 × 1920');
  expect(meta).toHaveTextContent(/上传 \d{4}-\d{2}-\d{2} \d{2}:\d{2}/);
  expect(screen.getByText('被 1 个素材包引用')).toBeVisible();
  expect(screen.getByRole('button', { name: '删除 ' + referenced.filename })).toBeDisabled();
  const other = (await screen.findByText(/编号 2/)).closest('.media-card-meta') as HTMLElement;
  expect(other).toHaveTextContent('上传 —');
  expect(other).toHaveTextContent('时长 —');
  expect(other).toHaveTextContent('画面 —');
});

it('shows a labelled skeleton while the first page is loading', async () => {
  let release!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => { release = resolve; });
  vi.stubGlobal('fetch', apiFetch(async () => pending));
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  const skeleton = await screen.findByRole('status', { name: '正在加载素材列表' });
  expect(skeleton).toHaveAttribute('data-media-skeleton');
  release(json(list([image], 1)));
  expect(await screen.findByRole('heading', { name: image.filename })).toBeVisible();
  expect(screen.queryByRole('status', { name: '正在加载素材列表' })).toBeNull();
});

it('keeps loaded cards and reports a failed next page', async () => {
  const user = userEvent.setup({ delay: null });
  const fetcher = apiFetch(async (url) => params(url).get('cursor') === 'TEST_next'
    ? json({}, 403) : json(list([image], 2, 'TEST_next')));
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await screen.findByRole('heading', { name: image.filename });
  await user.click(button('加载更多'));
  expect(await screen.findByText('加载更多失败')).toBeVisible();
  expect(screen.getByText('你没有权限查看此内容。')).toBeVisible();
  expect(screen.getByRole('button', { name: '重试加载' })).toBeVisible();
  expect(screen.getByRole('heading', { name: image.filename })).toBeVisible();
});

it('queues extra files, states the upload limits and hints duplicate names', async () => {
  const user = userEvent.setup({ delay: null });
  vi.stubGlobal('XMLHttpRequest', Upload);
  const first = new File(['aaa'], 'TEST_first.png', { type: 'image/png' });
  const pendingFile = new File(['bbb'], 'TEST_second.png', { type: 'image/png' });
  let uploads = 0;
  const fetcher = apiFetch(async (url) => {
    if (url.includes('limit=50')) return json(list([{ ...image, filename: 'TEST_first.png' }]));
    if (url.endsWith('/assets/upload-url')) { uploads += 1; return json(ticket(1 + uploads), 201); }
    if (url.endsWith('/confirm')) {
      const id = Number(/assets\/(\d+)\/confirm/.exec(url)![1]);
      return json({ asset_id: id, status: 'ready', object_key: 'TEST_k' + id, size_bytes: 3, content_type: 'image/png' });
    }
    return json(list([], 0));
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(button('上传素材'));
  const dialog = await screen.findByRole('dialog', { name: '上传素材' });
  expect(within(dialog).getByText(/单个不超过 20 MiB/)).toBeVisible();
  expect(within(dialog).getByText(/单个不超过 200 MiB/)).toBeVisible();
  const input = within(dialog).getByLabelText('素材文件');
  expect(input).toHaveAttribute('multiple');
  fireEvent.change(input, { target: { files: [first, pendingFile] } });
  expect(await screen.findByText('另有 1 个文件等待上传。')).toBeVisible();
  expect(await screen.findByText('「TEST_first.png」与库内已有素材同名，仍可继续上传。')).toBeVisible();
  await user.click(button('开始上传'));
  await waitFor(() => expect(Upload.all).toHaveLength(1));
  await act(async () => Upload.all[0].onload?.());
  await waitFor(() => expect(Upload.all).toHaveLength(2));
  await act(async () => Upload.all[1].onload?.());
  expect(await screen.findByText('已入库「TEST_second.png」。')).toBeVisible();
  expect(fetcher.mock.calls.filter((call) => call[0].endsWith('/assets/upload-url'))).toHaveLength(2);
});

it('skips the duplicate lookup for a file name longer than the keyword limit', async () => {
  const user = userEvent.setup({ delay: null });
  const longName = 'T'.repeat(117) + '.png';
  const fetcher = apiFetch(async () => json(list([], 0)));
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(button('上传素材'));
  fireEvent.change(screen.getByLabelText('素材文件'), {
    target: { files: [new File(['abc'], longName, { type: 'image/png' })] },
  });
  expect(await screen.findByText(longName)).toBeVisible();
  expect(fetcher.mock.calls.some((call) => call[0].includes('limit=50'))).toBe(false);
  expect(screen.queryByText(/与库内已有素材同名/)).toBeNull();
});

it('offers download and edit in the preview while caption upload stays in the editor', async () => {
  const user = userEvent.setup({ delay: null });
  const fetcher = apiFetch(async (url) => url.endsWith('/assets/3') ? json(clip) : json(list([clip], 1)));
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await screen.findByRole('button', { name: '查看 ' + clip.filename }));
  const dialog = await screen.findByRole('dialog', { name: clip.filename });
  expect(dialog).toHaveAttribute('aria-modal', 'true');
  const download = within(dialog).getByRole('link', { name: '下载' });
  expect(download).toHaveAttribute('href', clip.url);
  expect(download).toHaveAttribute('download', clip.filename);
  expect(await within(dialog).findByLabelText('视频预览 ' + clip.filename)).toBeVisible();
  expect(within(dialog).queryByLabelText('字幕文件')).toBeNull();
  expect(within(dialog).queryByText(/未提供字幕/)).toBeNull();
  await user.click(within(dialog).getByRole('button', { name: '编辑' }));
  const editor = await screen.findByRole('dialog', { name: '编辑素材' });
  expect(within(editor).getByText('未提供字幕')).toBeVisible();
  expect(within(editor).getByLabelText('字幕文件')).toBeInTheDocument();
  expect(within(editor).getByRole('button', { name: '上传字幕' })).toBeVisible();
});

it('closes the preview with Escape and returns focus to the launching button', async () => {
  const user = userEvent.setup({ delay: null });
  const fetcher = apiFetch(async (url) => url.endsWith('/assets/3') ? json(clip) : json(list([clip], 1)));
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  const trigger = await screen.findByRole('button', { name: '查看 ' + clip.filename });
  trigger.focus();
  await user.keyboard('{Enter}');
  await screen.findByRole('dialog', { name: clip.filename });
  expect(window.location.search).toBe('?view=all&asset=3');
  await user.keyboard('{Escape}');
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  await waitFor(() => expect(trigger).toHaveFocus());
  expect(window.location.search).toBe('?view=all');
});

it('keeps the cover checkbox, selected card and scroll offset styles', () => {
  const css = readFileSync('src/pages/media-assets/media-workspace.css', 'utf8');
  expect(css).toMatch(/\.media-card-selected/);
  expect(css).toMatch(/scroll-margin-top:\s*120px/);
  expect(css).toMatch(/media-linked-check[^}]*min-width:\s*28px/);
  expect(css).toMatch(/media-linked-check[^}]*min-height:\s*28px/);
});

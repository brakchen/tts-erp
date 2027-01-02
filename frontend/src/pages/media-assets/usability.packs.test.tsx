import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import MediaAssets from './index';
import { PackCatalog, PackDetail, PackPicker } from './PackViews';

const bootstrap: PageProps['bootstrap'] = {
  rootPath: '/tts', pageId: 'media-assets', releaseId: 'TEST', navigation: [],
  roleCapabilities: { readwrite: true, admin: true },
};
const created = '2026-12-30T00:00:00Z';
const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
const params = (url: string) => new URL(url, location.origin).searchParams;
const button = (name: string | RegExp) => screen.getByRole('button', { name });

function clip(id: number) {
  return {
    asset_id: id, kind: 'video', filename: 'TEST_clip' + id + '.mp4', content_type: 'video/mp4', size_bytes: 3,
    description: null, tags: [], status: 'ready', failure_reason: null, uploaded_at: created,
    uploaded_by_prefix: 'TEST', created_at: created, url: 'https://minio.test/TEST_clip' + id + '.mp4',
    url_expires_at: null,
  };
}
function packVideos(ids: number[]) {
  return { items: ids.map((id, index) => ({ position: index + 1, asset: clip(id) })), total: ids.length };
}
function packFeed(items: unknown[]) {
  return { items, total: items.length, nextCursor: null };
}
const pack9 = { packId: 9, name: 'TEST_模板9', videoCount: 2, category: 'TEST', templateNumber: 9 };

afterEach(() => {
  toastQueue.clear();
  history.replaceState(null, '', '/');
});

it('separates a filtered-out pack list from an empty library and clears the filters', async () => {
  const user = userEvent.setup({ delay: null });
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/packs/categories')) return json([]);
    if (url.includes('/packs?')) return json(params(url).has('keyword') ? packFeed([]) : packFeed([pack9]));
    throw new Error('Unexpected request: ' + url);
  }));
  render(<><PackCatalog bootstrap={bootstrap} canWrite={false} revision={0} onOpen={vi.fn()} /><Toast.Provider /></>);
  await screen.findByRole('heading', { name: 'TEST_模板9' });
  expect(screen.getByText('只识别“分类 / 模板N”内的直接视频，分类根目录的散落素材会被忽略。')).toBeVisible();
  expect(screen.getAllByRole('button', { name: '查询' })).toHaveLength(1);
  await user.type(screen.getByLabelText('搜索素材包'), 'TEST_none');
  await user.click(button('查询'));
  expect(await screen.findByText('没有符合条件的素材包。')).toBeVisible();
  expect(screen.queryByText('资产库还没有素材包。')).toBeNull();
  await user.click(button('清除筛选'));
  expect(await screen.findByRole('heading', { name: 'TEST_模板9' })).toBeVisible();
});

it('names an empty asset library instead of blaming the filters', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/packs/categories')) return json([]);
    if (url.includes('/packs?')) return json(packFeed([]));
    throw new Error('Unexpected request: ' + url);
  }));
  render(<><PackCatalog bootstrap={bootstrap} canWrite={false} revision={0} onOpen={vi.fn()} /><Toast.Provider /></>);
  expect(await screen.findByText('资产库还没有素材包。')).toBeVisible();
  expect(screen.queryByRole('button', { name: '清除筛选' })).toBeNull();
});

it('opens a pack from the whole card without opening it twice from its button', async () => {
  const user = userEvent.setup({ delay: null });
  const onOpen = vi.fn();
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/packs/categories')) return json([]);
    if (url.includes('/packs?')) return json(packFeed([pack9]));
    throw new Error('Unexpected request: ' + url);
  }));
  render(<><PackCatalog bootstrap={bootstrap} canWrite={false} revision={0} onOpen={onOpen} /><Toast.Provider /></>);
  fireEvent.click(await screen.findByRole('heading', { name: 'TEST_模板9' }));
  expect(onOpen).toHaveBeenCalledWith('9');
  onOpen.mockClear();
  await user.click(button('打开素材包 TEST_模板9'));
  expect(onOpen).toHaveBeenCalledTimes(1);
  expect(onOpen).toHaveBeenCalledWith('9');
});

it('marks how much of the selection each candidate pack already contains', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/packs/categories')) return json([]);
    if (url.includes('/packs?')) return json(packFeed([
      { packId: 9, name: 'TEST_全含', videoCount: 2, category: 'TEST', templateNumber: 9 },
      { packId: 10, name: 'TEST_部分', videoCount: 2, category: 'TEST', templateNumber: 10 },
    ]));
    if (url.endsWith('/packs/9/videos')) return json(packVideos([2, 3]));
    if (url.endsWith('/packs/10/videos')) return json(packVideos([2, 5]));
    throw new Error('Unexpected request: ' + url);
  }));
  render(<><PackPicker root="/tts" assetIds={['2', '3']} onClose={vi.fn()} onDone={vi.fn()} /><Toast.Provider /></>);
  expect(await screen.findByText('已包含全部所选')).toBeVisible();
  expect(await screen.findByText('已包含 1 段')).toBeVisible();
});

it('reorders pack clips by dragging one onto another position', async () => {
  const writes: RequestInit[] = [];
  let order = [1, 2, 3];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/packs/9/videos/order')) {
      writes.push(init);
      order = JSON.parse(String(init.body)).assetIds.map(Number);
      return json(packVideos(order));
    }
    if (url.endsWith('/packs/9/videos')) return json(packVideos(order));
    if (url.endsWith('/packs/9')) return json({ ...pack9, videoCount: 3 });
    throw new Error('Unexpected request: ' + url);
  }));
  render(<><PackDetail bootstrap={bootstrap} id="9" canWrite backLabel="素材包" onBack={vi.fn()} onPreview={vi.fn()} /><Toast.Provider /></>);
  await screen.findByRole('button', { name: '上移 TEST_clip2.mp4' });
  const items = Array.from(document.querySelectorAll('.media-order-item'));
  expect(items).toHaveLength(3);
  const dataTransfer = { effectAllowed: '', dropEffect: '', setData: vi.fn(), getData: vi.fn(() => '0') };
  fireEvent.dragStart(items[0], { dataTransfer });
  expect(items[0].className).toContain('media-dragging');
  fireEvent.dragOver(items[2], { dataTransfer });
  expect(items[2]).toHaveAttribute('data-dragover', 'true');
  fireEvent.drop(items[2], { dataTransfer });
  await waitFor(() => expect(writes).toHaveLength(1));
  expect(writes[0].method).toBe('PUT');
  expect(JSON.parse(String(writes[0].body))).toEqual({ assetIds: ['2', '3', '1'] });
  await waitFor(() => expect(document.querySelectorAll('.media-order-item')[0]).toHaveTextContent('01 · TEST_clip2.mp4'));
  expect(await screen.findByText('片段顺序已保存。')).toBeVisible();
});

it('moves a clip to an exact position from the position field', async () => {
  const user = userEvent.setup({ delay: null });
  const writes: RequestInit[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/packs/9/videos/order')) {
      writes.push(init);
      return json(packVideos(JSON.parse(String(init.body)).assetIds.map(Number)));
    }
    if (url.endsWith('/packs/9/videos')) return json(packVideos([1, 2, 3]));
    if (url.endsWith('/packs/9')) return json({ ...pack9, videoCount: 3 });
    throw new Error('Unexpected request: ' + url);
  }));
  render(<><PackDetail bootstrap={bootstrap} id="9" canWrite backLabel="素材包" onBack={vi.fn()} onPreview={vi.fn()} /><Toast.Provider /></>);
  await screen.findByRole('button', { name: '上移 TEST_clip2.mp4' });
  await user.type(screen.getByLabelText('目标位置 TEST_clip1.mp4'), '3');
  await user.click(button('移到目标位置 TEST_clip1.mp4'));
  await waitFor(() => expect(writes).toHaveLength(1));
  expect(JSON.parse(String(writes[0].body))).toEqual({ assetIds: ['2', '3', '1'] });
  await waitFor(() => expect(document.querySelectorAll('.media-order-item')[0]).toHaveTextContent('01 · TEST_clip2.mp4'));
});

it('keeps the server order when a move-to write is rejected', async () => {
  const user = userEvent.setup({ delay: null });
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/packs/9/videos/order')) return json({ detail: 'PACK_ORDER_MEMBERS_REQUIRED' }, 422);
    if (url.endsWith('/packs/9/videos')) return json(packVideos([1, 2, 3]));
    if (url.endsWith('/packs/9')) return json({ ...pack9, videoCount: 3 });
    throw new Error('Unexpected request: ' + url);
  }));
  render(<><PackDetail bootstrap={bootstrap} id="9" canWrite backLabel="素材包" onBack={vi.fn()} onPreview={vi.fn()} /><Toast.Provider /></>);
  await screen.findByRole('button', { name: '上移 TEST_clip2.mp4' });
  await user.type(screen.getByLabelText('目标位置 TEST_clip1.mp4'), '3');
  await user.click(button('移到目标位置 TEST_clip1.mp4'));
  expect(await screen.findByText('包内成员已变化，请刷新后重试。')).toBeVisible();
  expect(document.querySelectorAll('.media-order-item')[0]).toHaveTextContent('01 · TEST_clip1.mp4');
});

it('opens a pack from the list and closes it with the browser and the page back control', async () => {
  const user = userEvent.setup({ delay: null });
  history.replaceState(null, '', '/?view=packs');
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/packs/categories')) return json([]);
    if (url.endsWith('/packs/9/videos')) return json(packVideos([1, 2]));
    if (url.endsWith('/packs/9')) return json(pack9);
    if (url.includes('/packs?')) return json(packFeed([pack9]));
    throw new Error('Unexpected request: ' + url);
  }));
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  const depth = window.history.length;
  await user.click(await screen.findByRole('button', { name: '打开素材包 TEST_模板9' }));
  expect(window.history.length).toBe(depth + 1);
  expect(window.location.search).toBe('?view=packs&pack=9');
  expect(await screen.findByRole('heading', { name: 'TEST_模板9' })).toBeVisible();
  act(() => window.history.back());
  await waitFor(() => expect(window.location.search).toBe('?view=packs'));
  expect(await screen.findByRole('button', { name: '打开素材包 TEST_模板9' })).toBeVisible();
  await user.click(button('打开素材包 TEST_模板9'));
  expect(await screen.findByRole('button', { name: /^← 素材包/ })).toBeVisible();
  await user.click(button(/^← 素材包/));
  await waitFor(() => expect(window.location.search).toBe('?view=packs'));
  expect(await screen.findByRole('button', { name: '打开素材包 TEST_模板9' })).toBeVisible();
});

it('previews a clip inside a pack with an edit entry and its own history step', async () => {
  const user = userEvent.setup({ delay: null });
  history.replaceState(null, '', '/?view=packs');
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/packs/categories')) return json([]);
    if (url.endsWith('/packs/9/videos')) return json(packVideos([1, 2]));
    if (url.endsWith('/packs/9')) return json(pack9);
    if (url.includes('/packs?')) return json(packFeed([pack9]));
    if (url.endsWith('/assets/2')) return json(clip(2));
    throw new Error('Unexpected request: ' + url);
  }));
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await screen.findByRole('button', { name: '打开素材包 TEST_模板9' }));
  const depth = window.history.length;
  await user.click(await screen.findByRole('button', { name: '预览 TEST_clip2.mp4' }));
  expect(window.history.length).toBe(depth + 1);
  expect(window.location.search).toBe('?view=packs&pack=9&asset=2');
  const dialog = await screen.findByRole('dialog', { name: 'TEST_clip2.mp4' });
  expect(within(dialog).getByRole('link', { name: '下载' })).toHaveAttribute('href', 'https://minio.test/TEST_clip2.mp4');
  expect(within(dialog).getByRole('button', { name: '编辑' })).toBeVisible();
  expect(within(dialog).queryByLabelText('字幕文件')).toBeNull();
  act(() => window.history.back());
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(window.location.search).toBe('?view=packs&pack=9');
  expect(await screen.findByRole('heading', { name: 'TEST_模板9' })).toBeVisible();
  await user.click(await screen.findByRole('button', { name: '预览 TEST_clip2.mp4' }));
  await user.click(within(await screen.findByRole('dialog', { name: 'TEST_clip2.mp4' })).getByRole('button', { name: '编辑' }));
  const editor = await screen.findByRole('dialog', { name: '编辑素材' });
  expect(within(editor).getByLabelText('字幕文件')).toBeInTheDocument();
});

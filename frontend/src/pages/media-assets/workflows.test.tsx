import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import MediaAssets from './index';

const bootstrap: PageProps['bootstrap'] = {
  rootPath: '/tts', pageId: 'media-assets', releaseId: 'TEST',
  navigation: [{ id: 'media-assets', href: '/tts/v2/pages/media-assets', group: 'TEST', label: '资产管理' }],
  roleCapabilities: { readwrite: true, admin: true },
};
const createdAt = '2026-11-04T00:00:00Z';
const asset = {
  asset_id: 2, kind: 'image', filename: 'TEST_图片.png', content_type: 'image/png',
  size_bytes: 3, tags: [] as string[], status: 'ready', created_at: createdAt, url: 'https://minio.test/image.png',
};
const page = (items = [asset]) => ({ items, total: items.length, limit: 12, offset: 0, nextCursor: null });
const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
function apiFetch(handler: (url: string, init: RequestInit) => Promise<Response>) {
  return vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/assets/tags')) return json([]);
    if (new URL(url, window.location.origin).pathname.endsWith('/packs')) return json({ items: [], total: 0, nextCursor: null });
    return handler(url, init);
  });
}
const ticket = {
  asset_id: 2, object_key: 'TEST_a', upload_url: 'https://minio.test/TEST_a',
  upload_expires_at: '2099-01-01T00:00:00Z', required_headers: { 'Content-Type': 'image/png', 'X-Test': 'TEST_signed' },
};
const confirmed = { asset_id: 2, status: 'ready', object_key: 'TEST_a', size_bytes: 3, content_type: 'image/png' };
const assetPath = '/assets/2';
const packReference = { packId: 4, name: 'TEST_素材包', position: 1 };

class Upload {
  static last: Upload | undefined;
  status = 200;
  upload: { onprogress?: (event: ProgressEvent) => void } = {};
  onload?: () => void;
  open = vi.fn();
  setRequestHeader = vi.fn();
  send() { Upload.last = this; }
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
  vi.useRealTimers();
  vi.unstubAllGlobals();
  Upload.last = undefined;
  history.replaceState(null, '', '/');
});

const button = (name: string) => screen.getByRole('button', { name });
const findButton = (name: string) => screen.findByRole('button', { name });
const findConfirmation = async () => within(await screen.findByRole('alertdialog'));

function chooseFile() {
  fireEvent.change(screen.getByLabelText('素材文件'), {
    target: { files: [new File(['abc'], asset.filename, { type: 'image/png' })] },
  });
}

async function finishTransfer() {
  await waitFor(() => expect(Upload.last).toBeDefined());
  await act(async () => Upload.last!.onload?.());
}

it('opens the native picker from a visible control and preserves the selected file on an empty selection event', async () => {
  const user = userEvent.setup({ delay: null });
  vi.stubGlobal('XMLHttpRequest', Upload);
  vi.stubGlobal('fetch', apiFetch(async (url) => url.endsWith('/upload-url') ? json(ticket, 201) : json(page())));
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(button('上传素材'));
  const input = screen.getByLabelText('素材文件') as HTMLInputElement;
  expect(input).not.toBeVisible();
  const open = vi.spyOn(input, 'click');
  await user.click(button('上传文件'));
  expect(open).toHaveBeenCalledTimes(1);
  chooseFile();
  const preview = await screen.findByRole('img', { name: '本地图片预览 ' + asset.filename });
  const previewUrl = preview.getAttribute('src');
  await user.clear(screen.getByLabelText('素材名称'));
  await user.type(screen.getByLabelText('素材名称'), 'TEST_只改显示名称');
  await user.click(button('选择标签'));
  await screen.findByText('暂无已有标签。');
  await user.type(screen.getByRole('searchbox', { name: '搜索标签' }), 'TEST_保留标签{Enter}');
  fireEvent.change(input, { target: { files: [] } });
  expect(button('更换文件')).toBeVisible();
  expect(within(screen.getByRole('dialog', { name: '上传素材' })).getByText(asset.filename, { exact: true })).toBeVisible();
  expect(screen.getByLabelText('素材名称')).toHaveValue('TEST_只改显示名称');
  expect(button('移除标签 TEST_保留标签')).toBeVisible();
  expect(preview).toHaveAttribute('src', previewUrl);
  expect(URL.revokeObjectURL).not.toHaveBeenCalled();
  await user.click(button('开始上传'));
  await waitFor(() => expect(Upload.last).toBeDefined());
  expect(button('更换文件')).toBeDisabled();
  expect(input).toBeDisabled();
});

it('requires explicit upload, separates 100% transfer from confirmation, and retries the same asset', async () => {
  const user = userEvent.setup({ delay: null });
  vi.stubGlobal('XMLHttpRequest', Upload);
  let finishConfirm!: (response: Response) => void;
  const firstConfirm = new Promise<Response>((resolve) => { finishConfirm = resolve; });
  let confirms = 0;
  const fetcher = apiFetch(async (url: string) => {
    if (url.endsWith('/upload-url')) return json(ticket, 201);
    if (url.endsWith('/confirm')) return ++confirms === 1 ? firstConfirm : json(confirmed);
    if (url.endsWith(assetPath)) return json(asset);
    const next = new URL(url, location.origin).searchParams.get('cursor') === 'TEST_next';
    return json({ ...page(next ? [{ ...asset, asset_id: 3, filename: 'TEST_续载.png' }] : [asset]), total: 2, nextCursor: next ? null : 'TEST_next' });
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.type(screen.getByLabelText('搜索素材'), 'TEST_filter');
  await user.click(button('搜索'));
  await user.click(await findButton('加载更多'));
  expect(await screen.findByRole('heading', { name: 'TEST_续载.png' })).toBeVisible();
  await user.click(button('上传素材'));
  chooseFile();
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/upload-url'))).toBe(false);
  await user.click(button('开始上传'));
  await waitFor(() => expect(Upload.last).toBeDefined());
  await act(async () => Upload.last!.upload.onprogress?.(new ProgressEvent('progress', { lengthComputable: true, loaded: 3, total: 3 })));
  expect(screen.getByText(/等待存储响应/)).toBeVisible();
  expect(screen.queryByText(/已入库「/)).not.toBeInTheDocument();
  expect(Upload.last!.setRequestHeader).toHaveBeenCalledWith('X-Test', 'TEST_signed');

  await finishTransfer();
  expect(await screen.findByText('传输完成，正在确认入库')).toBeVisible();
  expect(screen.getByRole('progressbar', { name: '传输完成' })).toHaveAttribute('aria-valuenow', '100');
  expect(screen.queryByText(/已入库「/)).not.toBeInTheDocument();
  finishConfirm(json({}, 503));
  await user.click(await findButton('重试入库'));
  expect(await screen.findByText('已入库「' + asset.filename + '」。')).toBeVisible();
  expect(screen.getByLabelText('搜索素材')).toHaveValue('TEST_filter');
  await user.click(button('查看刚上传的素材'));
  expect(await screen.findByRole('img', { name: '图片预览 ' + asset.filename })).toBeVisible();
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/upload-url'))).toHaveLength(1);
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/assets/2/confirm'))).toHaveLength(2);
  await user.click(button('关闭'));
  expect(screen.getByLabelText('搜索素材')).toHaveValue('TEST_filter');
  await waitFor(() => {
    const listReads = fetcher.mock.calls.filter(([url]) => url.includes('/assets?'));
    const latest = new URL(listReads.at(-1)![0], location.origin).searchParams;
    expect(latest.get('keyword')).toBe('TEST_filter');
    expect(latest.get('cursor')).toBe('');
  });
});

it('preserves a failed metadata edit and only writes changed fields', async () => {
  const user = userEvent.setup({ delay: null });
  const stored = { ...asset, description: 'TEST_保留说明 ', tags: ['TEST_有,标点'] };
  let writes = 0;
  const fetcher = apiFetch(async (url: string, init: RequestInit) => {
    if (init.method === 'PATCH') {
      expect(JSON.parse(String(init.body))).toEqual({ filename: 'TEST_修改后' });
      return ++writes === 1 ? json({}, 422) : json({ ...stored, filename: 'TEST_修改后' });
    }
    if (url.endsWith(assetPath)) return json(stored);
    return json(page([stored]));
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await findButton('编辑 ' + asset.filename));
  const field = screen.getByLabelText('素材名称');
  await user.clear(field);
  expect(button('保存资料')).toBeDisabled();
  await user.type(field, 'TEST_修改后');
  await user.click(button('保存资料'));
  expect(await screen.findByText(/保存未完成/)).toBeVisible();
  expect(field).toHaveValue('TEST_修改后');
  await user.click(button('保存资料'));
  expect(await screen.findByText(/素材资料已保存/)).toBeVisible();
  expect(writes).toBe(2);
});

it('asks before discarding asset A and never applies its draft to asset B', async () => {
  const user = userEvent.setup({ delay: null });
  const second = { ...asset, asset_id: 4, filename: 'TEST_第二张.png' };
  const fetcher = apiFetch(async (url: string) => {
    if (url.endsWith(assetPath)) return json(asset);
    if (url.endsWith('/assets/4')) return json(second);
    return json(page([asset, second]));
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await findButton('编辑 ' + asset.filename));
  await user.type(screen.getByLabelText('素材名称'), 'TEST_草稿');
  await user.click(button('取消'));
  const warning = within(await screen.findByRole('alertdialog'));
  await user.click(warning.getByRole('button', { name: '继续处理' }));
  expect(screen.getByLabelText('素材名称')).toHaveValue(asset.filename + 'TEST_草稿');
  await user.click(button('取消'));
  await user.click(await findButton('确认放弃'));
  await user.click(await findButton('编辑 ' + second.filename));
  expect(screen.getByLabelText('素材名称')).toHaveValue(second.filename);
});

it('blocks deletion with fresh pack references', async () => {
  const user = userEvent.setup({ delay: null });
  let detailReads = 0;
  let finishImpact!: (response: Response) => void;
  const impact = new Promise<Response>((resolve) => { finishImpact = resolve; });
  const fetcher = apiFetch(async (url: string, init: RequestInit) => {
    if (init.method === 'DELETE') throw new Error('referenced assets must not be deleted');
    if (url.endsWith(assetPath)) {
      if (++detailReads === 1) return impact;
      return json({ ...asset, usedByPacks: [packReference] });
    }
    return json(page());
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await findButton('删除 ' + asset.filename));
  const confirmation = await findConfirmation();
  const confirm = confirmation.getByRole('button', { name: '确认删除' });
  expect(confirm).toBeDisabled();
  finishImpact(json({}, 503));
  expect(await screen.findByText('素材引用不可用')).toBeVisible();
  expect(confirm).toBeDisabled();
  await user.click(screen.getByRole('button', { name: '重试素材引用' }));
  expect(await confirmation.findByText(/请解除全部引用后再删除/)).toBeVisible();
  expect(confirm).toBeDisabled();
  expect(fetcher.mock.calls.some(([, init]) => init.method === 'DELETE')).toBe(false);
});

it('keeps the detail and refreshes pack references when a concurrent write rejects deletion', async () => {
  const user = userEvent.setup({ delay: null });
  let blocked = false;
  const fetcher = apiFetch(async (url: string, init: RequestInit) => {
    if (init.method === 'DELETE') { blocked = true; return json({ detail: 'ASSET_IN_USE' }, 409); }
    if (url.endsWith(assetPath)) return json({ ...asset, usedByPacks: blocked ? [packReference] : [] });
    return json(page());
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await findButton('删除 ' + asset.filename));
  const confirmation = await findConfirmation();
  await waitFor(() => expect(confirmation.getByRole('button', { name: '确认删除' })).toBeEnabled());
  await user.click(confirmation.getByRole('button', { name: '确认删除' }));
  expect(await confirmation.findByText(/请解除全部引用后再删除/)).toBeVisible();
  expect(screen.getByText('此素材仍被引用。请先解除全部引用，再从素材库删除。').closest('[data-slot="toast"]')).not.toBeNull();
  expect(confirmation.getByRole('button', { name: '确认删除' })).toBeDisabled();
  await user.click(confirmation.getByRole('button', { name: '取消' }));
  expect(screen.getByRole('heading', { name: asset.filename })).toBeVisible();
  expect(screen.queryByText(/已从素材库删除/)).not.toBeInTheDocument();
});

it('distinguishes denied reads from empty results and renews a failed preview', async () => {
  const user = userEvent.setup({ delay: null });
  let reads = 0;
  let detailReads = 0;
  vi.stubGlobal('fetch', apiFetch(async (url: string) => {
    if (url.endsWith(assetPath)) return json({ ...asset, url: 'https://minio.test/preview-' + ++detailReads + '.png' });
    if (++reads === 1) return json({}, 403);
    return json(page());
  }));
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  expect(await screen.findByText('你没有权限查看此内容。')).toBeVisible();
  expect(screen.queryByText('素材库还没有文件。')).not.toBeInTheDocument();
  await user.click(button('重试素材列表'));
  await user.click(await findButton('查看 ' + asset.filename));
  fireEvent.error(await screen.findByRole('img', { name: '图片预览 ' + asset.filename }));
  await user.click(await findButton('重新获取预览'));
  expect(await screen.findByRole('img', { name: '图片预览 ' + asset.filename })).toHaveAttribute('src', 'https://minio.test/preview-2.png');
});

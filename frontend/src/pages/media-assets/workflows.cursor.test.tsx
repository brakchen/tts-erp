import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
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

it('keeps newly filtered cards when an older cursor request finishes late', async () => {
  const user = userEvent.setup({ delay: null });
  const second = { ...asset, asset_id: 3, filename: 'TEST_filtered.png' };
  let release!: (response: Response) => void;
  const delayed = new Promise<Response>((resolve) => { release = resolve; });
  const fetcher = apiFetch(async (url) => {
    const params = new URL(url, location.origin).searchParams;
    if (params.has('keyword')) return json(page([second]));
    if (params.get('cursor') === 'TEST_next') return delayed;
    return json({ ...page(), nextCursor: 'TEST_next' });
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await screen.findByRole('button', { name: '加载更多' }));
  await waitFor(() => expect(fetcher.mock.calls.some(([url]) => url.includes('TEST_next'))).toBe(true));
  await user.type(screen.getByLabelText('搜索素材'), 'TEST_filtered');
  await user.click(button('查询'));
  expect(await screen.findByRole('heading', { name: second.filename })).toBeVisible();
  await act(async () => release(json(page([asset]))));
  expect(screen.queryByRole('heading', { name: asset.filename })).not.toBeInTheDocument();
});

it('blocks unsupported replacement files before preview or requesting an upload ticket', async () => {
  const user = userEvent.setup({ delay: null });
  const fetcher = apiFetch(async () => json(page()));
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(button('上传素材'));

  const input = screen.getByLabelText('素材文件');
  const image = new File(['abc'], 'TEST_local.png', { type: 'image/png' });
  fireEvent.change(input, { target: { files: [image] } });
  expect(button('开始上传')).toBeEnabled();

  fireEvent.change(input, { target: { files: [new File(['text'], 'TEST_notes.txt', { type: 'text/plain' })] } });
  expect(screen.getByText(/不支持此文件格式/).closest('[data-slot="toast"]')).not.toBeNull();
  expect(button('开始上传')).toBeDisabled();
  expect(screen.queryByRole('img', { name: /本地图片预览/ })).not.toBeInTheDocument();
  expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
  expect(fetcher.mock.calls.some(([, init]) => init.method === 'POST')).toBe(false);

  fireEvent.change(input, { target: { files: [image] } });
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(button('开始上传')).toBeEnabled();
});

it('previews the selected local file before upload and releases URLs on replacement and departure', async () => {
  const user = userEvent.setup({ delay: null });
  vi.stubGlobal('XMLHttpRequest', Upload);
  const fetcher = apiFetch(async () => json(page()));
  vi.stubGlobal('fetch', fetcher);
  const view = render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(button('上传素材'));
  const image = new File(['abc'], 'TEST_local.png', { type: 'image/png' });
  fireEvent.change(screen.getByLabelText('素材文件'), { target: { files: [image] } });
  expect(await screen.findByRole('img', { name: '本地图片预览 ' + image.name })).toHaveAttribute('src', 'blob:TEST_local_1');
  expect(URL.createObjectURL).toHaveBeenCalledWith(image);
  expect(Upload.last).toBeUndefined();
  expect(fetcher.mock.calls.some(([, init]) => init.method === 'POST')).toBe(false);

  const video = new File(['video'], 'TEST_local.mp4', { type: 'video/mp4' });
  fireEvent.change(screen.getByLabelText('素材文件'), { target: { files: [video] } });
  const preview = await screen.findByLabelText('本地视频预览 ' + video.name);
  expect(preview).toHaveAttribute('src', 'blob:TEST_local_2');
  expect(preview).toHaveAttribute('controls');
  expect(preview).toHaveAttribute('preload', 'metadata');
  expect(preview).not.toHaveAttribute('loading');
  expect(preview).toHaveAttribute('playsinline');
  expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:TEST_local_1');
  fireEvent.error(preview);
  expect(screen.getByText('暂时无法预览所选文件。你可以继续上传，或重新选择文件。')).toBeVisible();
  expect(button('开始上传')).toBeEnabled();
  expect(Upload.last).toBeUndefined();
  expect(fetcher.mock.calls.some(([, init]) => init.method === 'POST')).toBe(false);
  view.unmount();
  expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:TEST_local_2');
  expect(URL.revokeObjectURL).toHaveBeenCalledTimes(2);
});

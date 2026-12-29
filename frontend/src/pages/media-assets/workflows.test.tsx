import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import DigitalHumans from '../digital-humans';
import AssetPicker, { emptyPickerDraft } from '../digital-humans/AssetPicker';
import PickAssets from '../digital-humans/PickAssets';
import { decodeDigitalHuman, decodeDigitalHumanDetail } from './contracts';
import MediaAssets from './index';

const bootstrap: PageProps['bootstrap'] = {
  rootPath: '/tts', pageId: 'media-assets', releaseId: 'TEST',
  navigation: [
    { id: 'media-assets', href: '/tts/v2/pages/media-assets', group: 'TEST', label: '资产管理' },
    { id: 'digital-humans', href: '/tts/v2/pages/digital-humans', group: 'TEST', label: '数字人' },
  ],
  roleCapabilities: { readwrite: true, admin: true },
};
const createdAt = '2026-11-04T00:00:00Z';
const human = {
  digital_human_id: 1, name: 'TEST_数字人', description: 'TEST_现有说明',
  status: 'active', created_at: createdAt, asset_ids: [] as number[],
};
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
    const response = await handler(url.replace(/\?includeAssets=false$/, ''), init);
    const parsed = new URL(url, window.location.origin);
    if (parsed.pathname.endsWith('/digital-humans') && parsed.searchParams.has('cursor') && response.ok) {
      const rows = await response.json();
      return json({ items: rows, total: rows.length, nextCursor: null });
    }
    return response;
  });
}
const ticket = {
  asset_id: 2, object_key: 'TEST_a', upload_url: 'https://minio.test/TEST_a',
  upload_expires_at: '2099-01-01T00:00:00Z', required_headers: { 'Content-Type': 'image/png', 'X-Test': 'TEST_signed' },
};
const confirmed = { asset_id: 2, status: 'ready', object_key: 'TEST_a', size_bytes: 3, content_type: 'image/png' };
const assetPath = '/assets/2';
const humanPath = '/digital-humans/1';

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
const references = () => within(screen.getByRole('list', { name: '关联素材' }));
const findConfirmation = async () => within(await screen.findByRole('alertdialog'));

function renderLegacyPicker() {
  const onClose = vi.fn();
  render(<><PickAssets bootstrap={bootstrap} target={decodeDigitalHuman(human)} onClose={onClose} onChanged={() => undefined} /><Toast.Provider /></>);
  return onClose;
}

async function chooseStatus(user: ReturnType<typeof userEvent.setup>, label: string) {
  await user.click(screen.getByRole('button', { name: /状态/ }));
  await user.click(await screen.findByRole('option', { name: label }));
}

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

it('retries a failed association without creating or uploading another asset', async () => {
  const user = userEvent.setup({ delay: null });
  vi.stubGlobal('XMLHttpRequest', Upload);
  let linked = false;
  let attempts = 0;
  const fetcher = apiFetch(async (url: string, init: RequestInit) => {
    if (url.endsWith('/upload-url')) return json(ticket, 201);
    if (url.endsWith('/confirm')) return json(confirmed);
    if (url.endsWith(humanPath + '/assets')) {
      expect(JSON.parse(String(init.body))).toEqual({ assetId: '2' });
      if (++attempts === 1) return json({}, 403);
      linked = true;
      return json({ ...human, asset_ids: [2] });
    }
    if (url.endsWith(humanPath)) return json({ ...human, asset_ids: linked ? [2] : [], assets: linked ? [asset] : [] });
    if (url.includes('/assets?')) {
      const associated = new URL(url, window.location.origin).searchParams.has('digitalHumanId');
      return json(page(associated ? (linked ? [asset] : []) : linked ? [] : [asset]));
    }
    return json([{ ...human, asset_ids: linked ? [2] : [] }]);
  });
  vi.stubGlobal('fetch', fetcher);
  const onClose = renderLegacyPicker();
  await user.click(await findButton('上传新素材'));
  chooseFile();
  await user.click(button('开始上传'));
  await waitFor(() => expect(Upload.last!.setRequestHeader).toHaveBeenCalledWith('X-Test', 'TEST_signed'));
  await finishTransfer();
  expect(await screen.findByText(/尚未确认添加到/)).toBeVisible();
  expect(screen.getByRole('link', { name: '在新标签页查看已入库资产' })).toHaveAttribute('href', '/tts/v2/pages/media-assets?asset=2');
  await user.click(button('重试添加'));
  expect(await screen.findByText(/已入库并添加/)).toBeVisible();
  expect(screen.getByRole('heading', { name: '为「' + human.name + '」添加素材' })).toBeVisible();
  await waitFor(() => expect(button('取消')).toBeEnabled());
  await user.click(button('取消'));
  expect(onClose).toHaveBeenCalled();
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/upload-url'))).toHaveLength(1);
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/confirm'))).toHaveLength(1);
  expect(attempts).toBe(2);
});

it('keeps selections across searches and retries only the remaining asset after a partial submission', async () => {
  const user = userEvent.setup({ delay: null });
  const second = { ...asset, asset_id: 3, filename: 'TEST_第二张.png' };
  const writes: string[] = [];
  const linkedIds: number[] = [];
  const fetcher = apiFetch(async (url: string, init: RequestInit) => {
    if (url.endsWith(humanPath + '/assets')) {
      const { assetId } = JSON.parse(String(init.body));
      writes.push(assetId);
      if (writes.length === 2) return json({}, 503);
      linkedIds.push(Number(assetId));
      return json({ ...human, asset_ids: [...linkedIds] });
    }
    if (url.includes('/assets?')) {
      const params = new URL(url, window.location.origin).searchParams;
      if (!params.has('digitalHumanId')) expect(params.get('status')).toBe('ready');
      expect(params.get('excludeDigitalHumanId') === '1' || params.get('excludeDigitalHumanId') === null).toBe(true);
      const candidates = [asset, second].filter((row) => !params.get('keyword') || row.filename.includes(params.get('keyword')!));
      return json(page(candidates.filter((row) => params.has('digitalHumanId') ? linkedIds.includes(row.asset_id)
        : !params.has('excludeDigitalHumanId') || !linkedIds.includes(row.asset_id))));
    }
    if (url.endsWith(humanPath)) return json({ ...human, asset_ids: [...linkedIds], assets: [asset, second].filter((row) => linkedIds.includes(row.asset_id)) });
    return json([{ ...human, asset_ids: [...linkedIds] }]);
  });
  vi.stubGlobal('fetch', fetcher);
  const onClose = renderLegacyPicker();
  expect(button('确认添加（0）')).toBeDisabled();
  const card = (await screen.findByRole('checkbox', { name: asset.filename })).closest('li');
  expect(card).not.toBeNull();
  const thumbnails = within(card!).getAllByRole('img', { name: '图片预览 ' + asset.filename })
    .filter((image) => image.closest('details') === null);
  expect(thumbnails).toHaveLength(1);
  for (const thumbnail of thumbnails) {
    expect(thumbnail).toBeVisible();
    expect(thumbnail).toHaveAttribute('loading', 'lazy');
    expect(thumbnail).toHaveAttribute('width', '640');
    expect(thumbnail).toHaveAttribute('height', '360');
  }
  const details = card!.querySelector('details');
  expect(details).not.toBeNull();
  expect(details).not.toHaveAttribute('open');
  await user.click(within(details!).getByText('查看预览', { selector: 'summary' }));
  expect(details).toHaveAttribute('open');
  expect(within(details!).getByRole('img', { name: '图片预览 ' + asset.filename })).toBeVisible();
  await user.click(screen.getByRole('checkbox', { name: asset.filename }));
  await user.type(screen.getByLabelText('搜索素材'), second.filename);
  await user.click(button('搜索'));
  await user.click(await screen.findByRole('checkbox', { name: second.filename }));
  expect(writes).toEqual([]);
  await user.click(button('确认添加（2）'));
  expect(await screen.findByText(/待添加的勾选已保留/)).toBeVisible();
  await waitFor(() => expect(button('确认添加（1）')).toBeEnabled());
  expect(screen.getByRole('checkbox', { name: second.filename })).toBeChecked();
  expect(writes).toEqual(['2', '3']);

  await user.clear(screen.getByLabelText('搜索素材'));
  await user.click(button('搜索'));
  await user.click(screen.getByRole('checkbox', { name: '隐藏已选内容' }));
  expect(await screen.findByText('已添加至「' + human.name + '」')).toBeVisible();
  expect(screen.getByRole('checkbox', { name: asset.filename })).toBeChecked();
  expect(screen.getByRole('checkbox', { name: asset.filename })).toBeDisabled();
  expect(screen.queryByLabelText(/资产 ID/)).not.toBeInTheDocument();
  await user.click(button('确认添加（1）'));
  await waitFor(() => expect(onClose).toHaveBeenCalled());
  expect(writes).toEqual(['2', '3', '3']);
});

it('creates a persona in a dialog and shows its new card without changing routes', async () => {
  const user = userEvent.setup({ delay: null });
  const created = { ...human, digital_human_id: 3, name: 'TEST_新数字人' };
  let saved = false;
  const fetcher = apiFetch(async (url, init) => {
    if (init.method === 'POST') { saved = true; return json(created, 201); }
    const status = new URL(url, location.origin).searchParams.get('status');
    return json(status === 'archived' ? [] : saved ? [created, human] : [human]);
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><DigitalHumans bootstrap={bootstrap} /><Toast.Provider /></>);
  await chooseStatus(user, '已归档');
  await user.click(button('新建数字人'));
  const dialog = await screen.findByRole('dialog', { name: '新建数字人' });
  await user.type(within(dialog).getByLabelText('数字人名称'), created.name);
  await user.click(button('创建档案'));
  expect(await screen.findByText(/档案已创建/)).toBeVisible();
  expect(await screen.findByRole('heading', { name: created.name })).toBeVisible();
  expect(new URLSearchParams(location.search).has('human')).toBe(false);
  expect(fetcher.mock.calls.find(([, init]) => init.method === 'POST')?.[1].body)
    .toBe(JSON.stringify({ name: created.name, description: null }));
});

it('preserves a failed metadata edit and only writes changed fields', async () => {
  const user = userEvent.setup({ delay: null });
  const stored = { ...asset, description: 'TEST_保留说明 ', tags: ['TEST_有,标点'] };
  const used = [{ digital_human_id: 1, name: human.name, status: 'archived' }];
  let writes = 0;
  const fetcher = apiFetch(async (url: string, init: RequestInit) => {
    if (init.method === 'PATCH') {
      expect(JSON.parse(String(init.body))).toEqual({ filename: 'TEST_修改后' });
      return ++writes === 1 ? json({}, 422) : json({ ...stored, filename: 'TEST_修改后' });
    }
    if (url.endsWith(assetPath)) return json({ ...stored, used_by: used });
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

it('blocks deletion with fresh archived references', async () => {
  const user = userEvent.setup({ delay: null });
  let detailReads = 0;
  let finishImpact!: (response: Response) => void;
  const impact = new Promise<Response>((resolve) => { finishImpact = resolve; });
  const fetcher = apiFetch(async (url: string, init: RequestInit) => {
    if (init.method === 'DELETE') throw new Error('referenced assets must not be deleted');
    if (url.endsWith(assetPath)) {
      if (++detailReads === 1) return impact;
      return json({ ...asset, used_by: [{ digital_human_id: 1, name: human.name, status: 'archived' }] });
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
  expect(await confirmation.findByText(/请解除关联后再删除/)).toBeVisible();
  expect(confirm).toBeDisabled();
  expect(fetcher.mock.calls.some(([, init]) => init.method === 'DELETE')).toBe(false);
});

it('keeps the detail and refreshes references when a concurrent association rejects deletion', async () => {
  const user = userEvent.setup({ delay: null });
  let blocked = false;
  const fetcher = apiFetch(async (url: string, init: RequestInit) => {
    if (init.method === 'DELETE') { blocked = true; return json({ detail: 'ASSET_IN_USE' }, 409); }
    if (url.endsWith(assetPath)) return json({ ...asset, used_by: blocked ? [{ digital_human_id: 1, name: human.name, status: 'active' }] : [] });
    return json(page());
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await findButton('删除 ' + asset.filename));
  const confirmation = await findConfirmation();
  await waitFor(() => expect(confirmation.getByRole('button', { name: '确认删除' })).toBeEnabled());
  await user.click(confirmation.getByRole('button', { name: '确认删除' }));
  expect(await confirmation.findByText(/请解除关联后再删除/)).toBeVisible();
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

it('preserves A/B, query and type while C is uploaded and associated from the picker', async () => {
  const user = userEvent.setup({ delay: null });
  vi.stubGlobal('XMLHttpRequest', Upload);
  const second = { ...asset, asset_id: 3, filename: 'TEST_B.png' };
  const third = { ...asset, asset_id: 4, filename: 'TEST_C.png' };
  const linked: number[] = [];
  const writes: string[] = [];
  const fetcher = apiFetch(async (url: string, init: RequestInit) => {
    if (url.endsWith('/upload-url')) return json({ ...ticket, asset_id: 4 }, 201);
    if (url.endsWith('/confirm')) return json({ ...confirmed, asset_id: 4 });
    if (url.endsWith(humanPath + '/assets')) {
      const { assetId } = JSON.parse(String(init.body));
      writes.push(assetId); linked.push(Number(assetId));
      return json({ ...human, asset_ids: [...linked] });
    }
    if (url.endsWith(humanPath)) return json({ ...human, asset_ids: [...linked], assets: [asset, second, third].filter((row) => linked.includes(row.asset_id)) });
    if (url.includes('/assets?')) {
      const params = new URL(url, window.location.origin).searchParams;
      if (params.has('digitalHumanId')) return json(page([asset, second, third].filter((row) => linked.includes(row.asset_id))));
      expect(params.get('excludeDigitalHumanId')).toBe('1');
      return json(page([asset, second, third].filter((row) => !linked.includes(row.asset_id))));
    }
    return json([{ ...human, asset_ids: [...linked] }]);
  });
  vi.stubGlobal('fetch', fetcher);
  const onClose = renderLegacyPicker();
  await user.click(await screen.findByRole('checkbox', { name: asset.filename }));
  await user.click(screen.getByRole('checkbox', { name: second.filename }));
  expect(screen.getByRole('checkbox', { name: asset.filename })).toBeVisible();
  expect(writes).toEqual([]);
  await user.type(screen.getByLabelText('搜索素材'), 'TEST_');
  await user.click(button('搜索'));
  await user.click(button('上传新素材'));
  expect(screen.getByRole('dialog', { name: '上传新素材' })).toBeVisible();
  fireEvent.change(screen.getByLabelText('素材文件'), { target: { files: [new File(['abc'], third.filename, { type: 'image/png' })] } });
  await user.click(button('开始上传'));
  await finishTransfer();
  expect(await screen.findByText(/已入库并添加/)).toBeVisible();
  expect(screen.getByLabelText('搜索素材')).toHaveValue('TEST_');
  await waitFor(() => expect(button('确认添加（2）')).toBeEnabled());
  expect(await screen.findByRole('checkbox', { name: asset.filename })).toBeChecked();
  expect(screen.getByRole('checkbox', { name: second.filename })).toBeChecked();
  expect(writes).toEqual(['4']);
  await user.click(button('确认添加（2）'));
  await waitFor(() => expect(onClose).toHaveBeenCalled());
  expect(writes).toEqual(['4', '2', '3']);
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/upload-url'))).toHaveLength(1);
});

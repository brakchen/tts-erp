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

it.each([false, true])('waits for the post-upload profile read before a partial add (refresh failure: %s)', async (failRefresh) => {
  const user = userEvent.setup({ delay: null });
  vi.stubGlobal('XMLHttpRequest', Upload);
  const second = { ...asset, asset_id: 3, filename: 'TEST_delayed_B.png' };
  const third = { ...asset, asset_id: 4, filename: 'TEST_delayed_C.png' };
  const linked: number[] = [];
  const writes: string[] = [];
  let detailReads = 0;
  let failedB = false;
  let capturedRefresh: Response | undefined;
  let releaseRefresh!: (response: Response) => void;
  const delayedRefresh = new Promise<Response>((resolve) => { releaseRefresh = resolve; });
  const fetcher = apiFetch(async (url: string, init: RequestInit) => {
    if (url.endsWith('/upload-url')) return json({ ...ticket, asset_id: 4 }, 201);
    if (url.endsWith('/confirm')) return json({ ...confirmed, asset_id: 4 });
    if (url.endsWith(humanPath + '/assets')) {
      const { assetId } = JSON.parse(String(init.body));
      writes.push(assetId);
      if (assetId === '3' && !failedB) { failedB = true; return json({}, 503); }
      linked.push(Number(assetId));
      return json({ ...human, asset_ids: [...linked] });
    }
    if (url.endsWith(humanPath)) {
      const snapshot = json({ ...human, asset_ids: [...linked], assets: [asset, second, third].filter((row) => linked.includes(row.asset_id)) });
      if (++detailReads === 2) { capturedRefresh = snapshot; return delayedRefresh; }
      return snapshot;
    }
    if (url.includes('/assets?')) {
      const associated = new URL(url, window.location.origin).searchParams.has('digitalHumanId');
      return json(page([asset, second, third].filter((row) => associated === linked.includes(row.asset_id))));
    }
    return json([{ ...human, asset_ids: [...linked] }]);
  });
  vi.stubGlobal('fetch', fetcher);
  const onClose = renderLegacyPicker();
  await user.click(await screen.findByRole('checkbox', { name: asset.filename }));
  await user.click(screen.getByRole('checkbox', { name: second.filename }));
  await user.click(button('上传新素材'));
  fireEvent.change(screen.getByLabelText('素材文件'), { target: { files: [new File(['abc'], third.filename, { type: 'image/png' })] } });
  await user.click(button('开始上传'));
  await finishTransfer();
  await waitFor(() => expect(capturedRefresh).toBeDefined());
  expect(await screen.findByText('正在加载目标档案…')).toBeVisible();
  expect(button('确认添加（2）')).toBeDisabled();
  expect(button('上传新素材')).toBeDisabled();
  expect(writes).toEqual(['4']);

  await act(async () => releaseRefresh(failRefresh ? json({}, 503) : capturedRefresh!));
  if (failRefresh) {
    expect(await screen.findByText('目标档案不可用')).toBeVisible();
    expect(button('确认添加（2）')).toBeDisabled();
    expect(writes).toEqual(['4']);
    await user.click(await findButton('重试目标档案'));
  }
  await waitFor(() => expect(button('确认添加（2）')).toBeEnabled());
  await user.click(button('确认添加（2）'));
  await waitFor(() => expect(writes).toEqual(['4', '2', '3']));
  expect(await screen.findByText(/待添加的勾选已保留/)).toBeVisible();
  expect(writes).toEqual(['4', '2', '3']);
  await waitFor(() => expect(button('确认添加（1）')).toBeEnabled());
  expect(await screen.findByRole('checkbox', { name: second.filename })).toBeChecked();
  await waitFor(() => expect(screen.queryByRole('checkbox', { name: asset.filename })).not.toBeInTheDocument());
  await user.click(button('确认添加（1）'));
  await waitFor(() => expect(onClose).toHaveBeenCalled());
  expect(writes).toEqual(['4', '2', '3', '3']);
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/upload-url'))).toHaveLength(1);
});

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
  await user.click(await findButton('加载更多'));
  await waitFor(() => expect(fetcher.mock.calls.some(([url]) => url.includes('TEST_next'))).toBe(true));
  await user.type(screen.getByLabelText('搜索素材'), 'TEST_filtered');
  await user.click(button('搜索'));
  expect(await screen.findByRole('heading', { name: second.filename })).toBeVisible();
  await act(async () => release(json(page([asset]))));
  expect(screen.queryByRole('heading', { name: asset.filename })).not.toBeInTheDocument();
});

it('starts at the first cursor when returning to a previously extended status filter', async () => {
  const user = userEvent.setup({ delay: null });
  const older = { ...human, digital_human_id: 2, name: 'TEST_更早的档案' };
  const fetcher = vi.fn(async (url: string) => {
    const params = new URL(url, location.origin).searchParams;
    if (params.get('status') === 'archived') return json({ items: [], total: 0, nextCursor: null });
    if (params.get('cursor')) return json({ items: [older], total: 2, nextCursor: null });
    return json({ items: [human], total: 2, nextCursor: 'TEST_next' });
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><DigitalHumans bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await findButton('加载更多'));
  expect(await screen.findByRole('heading', { name: older.name })).toBeVisible();
  await chooseStatus(user, '已归档');
  await screen.findByText('暂无已归档的档案。');
  await chooseStatus(user, '启用中');
  expect(await screen.findByRole('heading', { name: human.name })).toBeVisible();
  expect(screen.queryByRole('heading', { name: older.name })).not.toBeInTheDocument();
  expect(new URL(fetcher.mock.calls.at(-1)![0], location.origin).searchParams.get('cursor')).toBe('');
});

it('confirms archiving before a write and keeps its pending confirmation exclusive', async () => {
  const user = userEvent.setup({ delay: null });
  let stored = { ...human, asset_ids: [2], assets: [asset] };
  let releaseWrite!: (response: Response) => void;
  const delayedWrite = new Promise<Response>((resolve) => { releaseWrite = resolve; });
  const fetcher = apiFetch(async (url: string, init: RequestInit) => {
    if (url.endsWith(humanPath)) {
      if (init.method === 'PATCH') {
        const body = JSON.parse(String(init.body));
        if (body.status === 'archived') return delayedWrite;
        stored = { ...stored, status: 'active' };
      }
      return json(stored);
    }
    const status = new URL(url, window.location.origin).searchParams.get('status');
    return json(!status || stored.status === status ? [stored] : []);
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><DigitalHumans bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await findButton('归档 ' + human.name));
  let confirmation = await findConfirmation();
  expect(confirmation.getByRole('heading', { name: '归档「' + human.name + '」' })).toBeVisible();
  expect(fetcher.mock.calls.some(([, init]) => init.method === 'PATCH')).toBe(false);
  await user.click(confirmation.getByRole('button', { name: '取消' }));
  expect(await screen.findByRole('heading', { name: human.name })).toBeVisible();
  await user.click(button('归档 ' + human.name));
  confirmation = await findConfirmation();
  await user.click(confirmation.getByRole('button', { name: '确认归档' }));
  await waitFor(() => expect(fetcher.mock.calls.filter(([, init]) => init.method === 'PATCH')).toHaveLength(1));
  expect(confirmation.getByRole('button', { name: '取消' })).toBeDisabled();
  fireEvent.click(confirmation.getByRole('button', { name: '确认归档' }));
  expect(screen.queryByRole('button', { name: '编辑 ' + human.name })).not.toBeInTheDocument();
  stored = { ...stored, status: 'archived' };
  await act(async () => releaseWrite(json(stored)));
  expect(await screen.findByText('档案已移到「已归档」。')).toBeVisible();
  await chooseStatus(user, '已归档');
  await user.click(await findButton('恢复 ' + human.name));
  await screen.findByText(/档案已恢复/);
  await chooseStatus(user, '启用中');
  expect(await screen.findByRole('heading', { name: human.name })).toBeVisible();
  await user.click(await findButton('查看档案 ' + human.name));
  expect(await findButton('管理原有素材 · 1')).toBeVisible();
  expect(fetcher.mock.calls.filter(([, init]) => init.method === 'PATCH').map(([, init]) => JSON.parse(String(init.body)).status))
    .toEqual(['archived', 'active']);
});

it('keeps removal confirmation exclusive while pending and retains its failures', async () => {
  const user = userEvent.setup({ delay: null });
  let attached = true;
  let attempts = 0;
  let releaseRemoval!: (response: Response) => void;
  const removal = new Promise<Response>((resolve) => { releaseRemoval = resolve; });
  const fetcher = apiFetch(async (url: string, init: RequestInit) => {
    if (url.endsWith(humanPath + '/assets/2') && init.method === 'DELETE') {
      if (++attempts === 1) return json({}, 403);
      return removal;
    }
    if (url.endsWith(humanPath)) return json({ ...human, asset_ids: attached ? [2] : [], assets: attached ? [asset] : [] });
    if (url.includes('/assets?')) return json(page(attached ? [asset] : []));
    return json([{ ...human, asset_ids: attached ? [2] : [] }]);
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><DigitalHumans bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await findButton('查看档案 ' + human.name));
  await user.click(await findButton('管理原有素材 · 1'));
  await user.click(await findButton('移除关联 ' + asset.filename));
  const confirmation = await findConfirmation();
  await user.click(confirmation.getByRole('button', { name: '确认移除' }));
  expect((await screen.findByText('你没有权限执行此操作。')).closest('[data-slot="toast"]')).not.toBeNull();
  expect(screen.queryByRole('button', { name: '归档档案' })).not.toBeInTheDocument();
  await user.click(confirmation.getByRole('button', { name: '确认移除' }));
  await waitFor(() => expect(attempts).toBe(2));
  expect(confirmation.getByRole('button', { name: '取消' })).toBeDisabled();
  expect(confirmation.getByRole('button', { name: '确认移除' })).toHaveAttribute('aria-disabled', 'true');
  expect(screen.queryByRole('button', { name: '编辑档案' })).not.toBeInTheDocument();
  fireEvent.click(confirmation.getByRole('button', { name: '确认移除' }));
  expect(fetcher.mock.calls.some(([, init]) => init.method === 'PATCH')).toBe(false);
  expect(attempts).toBe(2);
  attached = false;
  await act(async () => releaseRemoval(json({})));
  expect(await screen.findByText(/已移除 1 项关联/)).toBeVisible();
  await waitFor(() => expect(references().queryByText(asset.filename)).not.toBeInTheDocument());
  expect(fetcher.mock.calls.some(([, init]) => init.method === 'PATCH')).toBe(false);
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

it('refreshes available rows and hidden matches when references change identity at the same count', async () => {
  const second = { ...asset, asset_id: 3, filename: 'TEST_other.png' };
  const all = [asset, second];
  let linkedIds = [asset.asset_id];
  const fetcher = apiFetch(async (url: string) => {
    const query = new URL(url, window.location.origin).searchParams;
    const matches = all.filter((row) => !query.get('keyword') || row.filename.includes(query.get('keyword')!));
    return json(page(matches.filter((row) => query.has('digitalHumanId') ? linkedIds.includes(row.asset_id)
      : !query.has('excludeDigitalHumanId') || !linkedIds.includes(row.asset_id))));
  });
  vi.stubGlobal('fetch', fetcher);
  const profile = () => decodeDigitalHumanDetail({
    ...human, asset_ids: linkedIds, assets: all.filter((row) => linkedIds.includes(row.asset_id)),
  });
  const draft = { ...emptyPickerDraft, keyword: asset.filename, query: asset.filename };
  const props = {
    root: '/tts', pending: false, error: '', draft, revision: 0, onDraft: vi.fn(),
    onAdd: vi.fn(), onClose: vi.fn(), onUpload: vi.fn(), targetRead: { loading: false, retry: vi.fn() },
  };
  const view = render(<><AssetPicker {...props} human={profile()} /><Toast.Provider /></>);
  expect(await screen.findByText('已隐藏 1 项已添加素材')).toBeVisible();
  expect(await screen.findByText('符合条件的素材均已添加。取消勾选“隐藏已选内容”可查看。')).toBeVisible();
  expect(screen.queryByRole('checkbox', { name: asset.filename })).not.toBeInTheDocument();

  linkedIds = [second.asset_id];
  view.rerender(<><AssetPicker {...props} human={profile()} /><Toast.Provider /></>);
  expect(await screen.findByRole('checkbox', { name: asset.filename })).toBeEnabled();
  expect(screen.getByRole('checkbox', { name: asset.filename })).not.toBeChecked();
  await waitFor(() => expect(screen.queryByText('已隐藏 1 项已添加素材')).not.toBeInTheDocument());

  view.rerender(<AssetPicker {...props} human={profile()}
    draft={{ ...draft, keyword: '', query: '', hideAssociated: false }} />);
  expect(await screen.findByRole('checkbox', { name: second.filename })).toBeChecked();
  expect(screen.getByRole('checkbox', { name: second.filename })).toBeDisabled();
  expect(screen.getByRole('checkbox', { name: asset.filename })).toBeEnabled();
  expect(screen.getByText('已添加至「' + human.name + '」')).toBeVisible();
  expect(fetcher.mock.calls.filter(([url]) => new URL(url, window.location.origin).searchParams.has('digitalHumanId')).length)
    .toBeGreaterThanOrEqual(2);
});

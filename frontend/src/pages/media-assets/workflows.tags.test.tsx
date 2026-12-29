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


// Keep independent tag-editing scenarios separate: the former combined path
// took 4.76s even alone on the validation VM, against Vitest's 5s case budget.
it('normalizes and reuses existing tags on Enter without submitting the editor', async () => {
  const user = userEvent.setup({ delay: null });
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    expect(init.method).toBe('GET');
    if (url.endsWith('/assets/tags')) return json(['TEST_有,标点', 'TEST_复用', 'TEST_a b']);
    if (url.endsWith(assetPath)) return json({ ...asset, used_by: [] });
    return json(page());
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await findButton('编辑 ' + asset.filename));
  const editor = within(await screen.findByRole('dialog', { name: '编辑素材' }));
  const input = editor.getByLabelText('新增标签');
  expect(input).not.toHaveAttribute('maxlength');
  await user.click(editor.getByRole('button', { name: '添加标签' }));
  expect(screen.getByText('请输入标签名称。').closest('[data-slot="toast"]')).not.toBeNull();
  fireEvent.change(input, { target: { value: '  TEST_a  \t b  ' } });
  await user.click(input);
  await user.keyboard('{Enter}');
  expect(editor.getAllByRole('row', { name: 'TEST_a b' })).toHaveLength(1);
  expect(editor.getByRole('row', { name: 'TEST_a b' })).toHaveAttribute('aria-selected', 'true');
  expect(input).toHaveValue('');
  await user.type(input, 'test_A B{Enter}');
  expect(editor.getAllByRole('row', { name: 'TEST_a b' })).toHaveLength(1);
  expect(editor.queryByRole('row', { name: 'test_A B' })).not.toBeInTheDocument();
  expect(screen.getAllByText('已选中现有标签「TEST_a b」。').length).toBeGreaterThan(0);
  expect(editor.getByText('已选 1 个 · 可多选，再次点击取消')).toBeVisible();
  await user.click(editor.getByRole('row', { name: 'TEST_a b' }));
  expect(editor.getByRole('row', { name: 'TEST_a b' })).not.toHaveAttribute('aria-selected', 'true');
  expect(fetcher.mock.calls.every(([, init]) => init.method === 'GET')).toBe(true);
});

it('adds whole comma-containing tags and button-added tags without duplicates or submission', async () => {
  const user = userEvent.setup({ delay: null });
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    expect(init.method).toBe('GET');
    if (url.endsWith('/assets/tags')) return json(['TEST_有,标点']);
    if (url.endsWith(assetPath)) return json({ ...asset, used_by: [] });
    return json(page());
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await findButton('编辑 ' + asset.filename));
  const editor = within(await screen.findByRole('dialog', { name: '编辑素材' }));
  const input = editor.getByLabelText('新增标签');
  await user.type(input, ' TEST_有,标点 {Enter}');
  expect(editor.getByRole('row', { name: 'TEST_有,标点' })).toHaveAttribute('aria-selected', 'true');
  expect(input).toHaveValue('');
  await user.type(input, 'TEST_按钮标签');
  await user.click(editor.getByRole('button', { name: '添加标签' }));
  expect(editor.getByRole('row', { name: 'TEST_按钮标签' })).toHaveAttribute('aria-selected', 'true');
  expect(editor.getByRole('row', { name: 'TEST_有,标点' })).toHaveAttribute('aria-selected', 'true');
  expect(input).toHaveValue('');
  await user.click(editor.getByRole('row', { name: 'TEST_按钮标签' }));
  expect(editor.queryByRole('row', { name: 'TEST_按钮标签' })).not.toBeInTheDocument();
  await user.type(input, 'TEST_有,标点{Enter}');
  expect(editor.getAllByRole('row', { name: 'TEST_有,标点' })).toHaveLength(1);
  expect(fetcher.mock.calls.every(([, init]) => init.method === 'GET')).toBe(true);
});

it('uses tag arrays and retains a pending tag after failed save until an explicit retry', async () => {
  const user = userEvent.setup({ delay: null });
  let patchCount = 0;
  const existingTags = ['TEST_有,标点'];
  const savedTags = [...existingTags, 'TEST_待保存'];
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/assets/tags')) return json(existingTags);
    if (init.method === 'PATCH') {
      patchCount += 1;
      expect(JSON.parse(String(init.body))).toEqual({ tags: savedTags });
      return patchCount === 1 ? json({}, 422) : json({ ...asset, tags: savedTags });
    }
    if (url.endsWith(assetPath)) return json({ ...asset, used_by: [] });
    return json(page());
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await findButton('编辑 ' + asset.filename));
  const editor = within(await screen.findByRole('dialog', { name: '编辑素材' }));
  await user.click(await editor.findByRole('row', { name: existingTags[0] }));
  const input = editor.getByLabelText('新增标签');
  await user.type(input, ' TEST_待保存 ');
  expect(patchCount).toBe(0);
  await user.click(editor.getByRole('button', { name: '保存资料' }));
  expect(await screen.findByText(/保存未完成/)).toBeVisible();
  expect(input).toHaveValue(' TEST_待保存 ');
  expect(editor.getByRole('row', { name: existingTags[0] })).toHaveAttribute('aria-selected', 'true');
  expect(patchCount).toBe(1);
  await user.click(editor.getByRole('button', { name: '保存资料' }));
  expect(await screen.findByText(/素材资料已保存/)).toBeVisible();
  expect(patchCount).toBe(2);
});

it('filters and explicitly adds upload tags without writing discarded or unselected queries', async () => {
  const user = userEvent.setup({ delay: null });
  vi.stubGlobal('XMLHttpRequest', Upload);
  const canonical = 'TEST_Existing Tag';
  const custom = 'TEST_上传,标签';
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/assets/tags')) return json([canonical, 'TEST_无关']);
    if (url.endsWith('/upload-url')) {
      expect(JSON.parse(String(init.body)).tags).toEqual([canonical, custom]);
      return json(ticket, 201);
    }
    if (url.endsWith('/confirm')) return json(confirmed);
    return json(page());
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(button('上传素材'));
  expect(screen.queryByRole('searchbox', { name: '搜索标签' })).not.toBeInTheDocument();
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/assets/tags'))).toBe(false);
  await user.click(button('选择标签'));
  await screen.findByRole('checkbox', { name: canonical });
  const search = () => screen.getByRole('searchbox', { name: '搜索标签' });
  // Paste completed search queries; selection still requires explicit actions.
  await user.click(search());
  await user.paste('TEST_取消候选');
  await user.keyboard('{Enter}');
  await user.click(button('取消'));
  await user.click(await findButton('确认放弃'));
  expect(fetcher.mock.calls.some(([, init]) => init.method === 'POST')).toBe(false);

  await user.click(button('上传素材'));
  chooseFile();
  await user.click(button('选择标签'));
  await screen.findByRole('checkbox', { name: canonical });
  expect(screen.queryByRole('checkbox', { name: 'TEST_取消候选' })).not.toBeInTheDocument();
  await user.click(search());
  await user.paste('  test_existing   TAG  ');
  expect(screen.queryByRole('checkbox', { name: 'TEST_无关' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /^新建/ })).not.toBeInTheDocument();
  await user.keyboard('{Enter}');
  expect(screen.getByRole('checkbox', { name: canonical })).toBeChecked();
  await user.click(search());
  await user.paste(custom);
  await user.click(button('新建「' + custom + '」'));
  expect(button('移除标签 ' + custom)).toBeVisible();
  await user.click(screen.getByRole('checkbox', { name: 'TEST_无关' }));
  await user.click(button('移除标签 TEST_无关'));
  expect(screen.getByRole('checkbox', { name: 'TEST_无关' })).not.toBeChecked();
  await user.click(search());
  await user.paste('TEST_只是搜索');
  await user.click(button('开始上传'));
  await finishTransfer();
  expect(await screen.findByText(/已入库「/)).toBeVisible();
});

it('preserves a typed space after an existing tag prefix until the complete tag is explicitly added', async () => {
  const user = userEvent.setup({ delay: null });
  const prefix = 'TEST_厨房';
  const complete = prefix + ' 场景';
  let writes = 0;
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/assets/tags')) return json([prefix]);
    if (init.method === 'PATCH') {
      writes += 1;
      expect(JSON.parse(String(init.body))).toEqual({ tags: [complete] });
      return json({ ...asset, tags: [complete] });
    }
    if (url.endsWith(assetPath)) return json({ ...asset, used_by: [] });
    return json(page());
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await findButton('编辑 ' + asset.filename));
  expect(await screen.findByRole('row', { name: prefix })).toBeVisible();
  const input = screen.getByLabelText('新增标签');
  await user.type(input, prefix + ' ');
  expect(input).toHaveValue(prefix + ' ');
  await user.type(input, '场景');
  expect(input).toHaveValue(complete);
  expect(screen.queryByRole('row', { name: complete })).not.toBeInTheDocument();
  expect(writes).toBe(0);
  await user.click(button('添加标签'));
  expect(screen.getByRole('row', { name: complete })).toHaveAttribute('aria-selected', 'true');
  expect(screen.getByRole('row', { name: prefix })).not.toHaveAttribute('aria-selected', 'true');
  expect(input).toHaveValue('');
  expect(writes).toBe(0);
  await user.click(button('保存资料'));
  expect(await screen.findByText(/素材资料已保存/)).toBeVisible();
  expect(writes).toBe(1);
});

it('reuses a pending existing tag at save without rewriting its raw input', async () => {
  const user = userEvent.setup({ delay: null });
  const canonical = 'TEST_Existing Tag';
  const raw = '  test_existing   TAG  ';
  let writes = 0;
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/assets/tags')) return json([canonical]);
    if (init.method === 'PATCH') {
      writes += 1;
      expect(JSON.parse(String(init.body))).toEqual({ tags: [canonical] });
      return json({ ...asset, tags: [canonical] });
    }
    if (url.endsWith(assetPath)) return json({ ...asset, tags: writes ? [canonical] : [], used_by: [] });
    return json(page());
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  await user.click(await findButton('编辑 ' + asset.filename));
  const option = await screen.findByRole('row', { name: canonical });
  const input = screen.getByLabelText('新增标签');
  await user.type(input, raw);
  expect(input).toHaveValue(raw);
  expect(option).not.toHaveAttribute('aria-selected', 'true');
  expect(writes).toBe(0);
  await user.click(button('保存资料'));
  expect(await screen.findByText(/素材资料已保存/)).toBeVisible();
  expect(writes).toBe(1);
});

it('waits for delayed tag candidates before saving a pending tag', async () => {
  const user = userEvent.setup({ delay: null });
  const canonical = 'TEST_Existing Tag';
  const raw = '  test_existing   TAG  ';
  let releaseCatalog!: (response: Response) => void;
  const delayedCatalog = new Promise<Response>((resolve) => { releaseCatalog = resolve; });
  let writes = 0;
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/assets/tags')) return delayedCatalog;
    if (init.method === 'PATCH') {
      writes += 1;
      expect(JSON.parse(String(init.body))).toEqual({ tags: [canonical] });
      return json({ ...asset, tags: [canonical] });
    }
    if (url.endsWith(assetPath)) return json({ ...asset, tags: writes ? [canonical] : [], used_by: [] });
    return json(page());
  });
  vi.stubGlobal('fetch', fetcher);
  render(<><MediaAssets bootstrap={bootstrap} /><Toast.Provider /></>);
  const submit = '保存资料';
  await user.click(await findButton('编辑 ' + asset.filename));
  expect(await screen.findByText('正在加载已有标签…')).toBeVisible();
  const input = screen.getByLabelText('新增标签');
  await user.type(input, raw);
  expect(input).toHaveValue(raw);
  expect(button('添加标签')).toBeDisabled();
  expect(button(submit)).toBeDisabled();
  await user.keyboard('{Enter}');
  expect(input).toHaveValue(raw);
  expect(screen.queryByRole('row', { name: canonical })).not.toBeInTheDocument();
  // JSDOM does not apply HeroUI's disabled pointer-events rule. Complete the
  // press fallback while controls are still disabled, before resolving the
  // catalog; enabling a control must still require a new explicit click.
  vi.useFakeTimers();
  try {
    const disabledUser = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    await act(async () => {
      for (const target of [button('添加标签'), button(submit)]) {
        let completed = false;
        const click = disabledUser.click(target).then(() => { completed = true; });
        // As in spu-profitability's clickWithFakeTimers: RTL's trailing 0ms drain
        // only auto-advances in Jest; Sinon moves nested 0ms timers to 1ms.
        await vi.advanceTimersByTimeAsync(0);
        if (!completed) await vi.advanceTimersByTimeAsync(1);
        await click;
      }
      await vi.runOnlyPendingTimersAsync();
    });
    expect(writes).toBe(0);
  } finally {
    vi.useRealTimers();
  }

  await act(async () => releaseCatalog(json([canonical])));
  expect(await screen.findByRole('row', { name: canonical })).toBeVisible();
  expect(input).toHaveValue(raw);
  expect(button('添加标签')).toBeEnabled();
  await waitFor(() => expect(button(submit)).toBeEnabled());
  expect(writes).toBe(0);
  await user.click(button(submit));
  expect(await screen.findByText(/素材资料已保存/)).toBeVisible();
  expect(writes).toBe(1);
});

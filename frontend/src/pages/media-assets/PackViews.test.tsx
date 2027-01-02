import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import { PackCatalog, PackDetail } from './PackViews';

const bootstrap: PageProps['bootstrap'] = {
  rootPath: '/tts', pageId: 'media-assets', releaseId: 'TEST', navigation: [],
  roleCapabilities: { readwrite: true, admin: true },
};
const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
const createdAt = '2026-12-30T00:00:00Z';
function asset(id: number, filename: string) {
  return {
    asset_id: id, kind: 'video', filename, content_type: 'video/mp4', size_bytes: 3,
    description: null, tags: [], status: 'ready', failure_reason: null, uploaded_at: createdAt,
    uploaded_by_prefix: 'TEST', created_at: createdAt, url: null, url_expires_at: null,
  };
}

function page(ids: number[]) {
  return {
    items: ids.map((id, index) => ({ position: index + 1, asset: asset(id, `TEST_clip${id}.mp4`) })),
    total: ids.length,
  };
}

afterEach(() => {
  toastQueue.clear();
  vi.unstubAllGlobals();
});

it('shows persisted pack order and saves a moved clip before rereading', async () => {
  const user = userEvent.setup({ delay: null });
  let order = [1, 2];
  let videoReads = 0;
  const writes: RequestInit[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/packs/9/videos/order')) {
      writes.push(init);
      order = JSON.parse(String(init.body)).assetIds.map(Number);
      return json(page(order));
    }
    if (url.endsWith('/packs/9/videos')) {
      videoReads++;
      return json(page(order));
    }
    if (url.endsWith('/packs/9')) return json({ packId: 9, name: 'TEST_模板', videoCount: 2 });
    throw new Error('Unexpected request: ' + url);
  }));
  render(<><PackDetail bootstrap={bootstrap} id="9" canWrite backLabel="素材包" onBack={vi.fn()} onPreview={vi.fn()} /><Toast.Provider /></>);

  const second = await screen.findByRole('button', { name: '上移 TEST_clip2.mp4' });
  await user.click(second);
  await screen.findByRole('button', { name: '下移 TEST_clip2.mp4' });
  expect(writes).toHaveLength(1);
  expect(writes[0].method).toBe('PUT');
  expect(JSON.parse(String(writes[0].body))).toEqual({ assetIds: ['2', '1'] });
  expect(order).toEqual([2, 1]);
  expect(videoReads).toBe(1);
});

it('keeps the current order and explains a rejected reorder', async () => {
  const user = userEvent.setup({ delay: null });
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/packs/9/videos/order')) return json({ detail: 'PACK_ORDER_MEMBERS_REQUIRED' }, 422);
    if (url.endsWith('/packs/9/videos')) return json(page([1, 2]));
    if (url.endsWith('/packs/9')) return json({ packId: 9, name: 'TEST_模板', videoCount: 2 });
    throw new Error('Unexpected request: ' + url);
  }));
  render(<><PackDetail bootstrap={bootstrap} id="9" canWrite backLabel="素材包" onBack={vi.fn()} onPreview={vi.fn()} /><Toast.Provider /></>);

  await user.click(await screen.findByRole('button', { name: '上移 TEST_clip2.mp4' }));
  expect(await screen.findByText('包内成员已变化，请刷新后重试。')).toBeVisible();
  expect(screen.getByRole('button', { name: '上移 TEST_clip2.mp4' })).toBeVisible();
});

it('applies pack keyword and category filters together', async () => {
  const user = userEvent.setup({ delay: null });
  const requests: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    requests.push(url);
    if (url.endsWith('/packs/categories')) return json(['短袖模板', '舞蹈动作视频模板']);
    if (url.includes('/packs?')) {
      const params = new URL(url, location.origin).searchParams;
      const filtered = params.get('category') === '短袖模板';
      return json({
        items: filtered ? [{ packId: 10, name: '短袖模板 / 模板10', videoCount: 2, category: '短袖模板', templateNumber: 10 }] : [],
        total: filtered ? 1 : 0,
        nextCursor: null,
      });
    }
    throw new Error('Unexpected request: ' + url);
  }));
  render(<><PackCatalog bootstrap={bootstrap} canWrite={false} revision={0} onOpen={vi.fn()} /><Toast.Provider /></>);

  await user.type(await screen.findByLabelText('搜索素材包'), '模板10');
  await user.click(screen.getByRole('button', { name: /分类/ }));
  await user.click(await screen.findByRole('option', { name: '短袖模板' }));
  await user.click(screen.getByRole('button', { name: '查询' }));
  expect(await screen.findByRole('heading', { name: '短袖模板 / 模板10' })).toBeVisible();
  const latest = new URL(requests.filter((url) => url.includes('/packs?')).at(-1)!, location.origin);
  expect(latest.searchParams.get('keyword')).toBe('模板10');
  expect(latest.searchParams.get('category')).toBe('短袖模板');
});

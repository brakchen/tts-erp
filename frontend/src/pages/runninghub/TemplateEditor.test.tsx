import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, expect, it, vi } from 'vitest';
import TemplateEditor from './TemplateEditor';

const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
const createdAt = '2026-12-30T00:00:00Z';
const person = {
  digital_human_id: '1', name: 'TEST_人物', description: null, status: 'active', created_at: createdAt, asset_ids: ['11', '12'],
};
function asset(id: string, filename: string) {
  return {
    asset_id: id, kind: 'video', filename, content_type: 'video/mp4', size_bytes: 3,
    description: null, tags: [], status: 'ready', failure_reason: null, uploaded_at: createdAt,
    uploaded_by_prefix: 'TEST', created_at: createdAt, url: null, url_expires_at: null,
  };
}

afterEach(() => {
  toastQueue.clear();
  vi.unstubAllGlobals();
});

it('reuses an associated pack in server order and allows a custom template name', async () => {
  const user = userEvent.setup();
  const clips = [asset('11', '分镜1.mp4'), asset('12', '分镜2.mp4')];
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.includes('/digital-humans?')) return json([person]);
    if (url.endsWith('/digital-humans/1?includePackVideos=true')) return json({ ...person, assets: clips });
    if (url.endsWith('/packs?digitalHumanId=1&limit=200')) {
      return json({ items: [{ packId: 9, name: '短袖模板 / 模板1', videoCount: 2, category: '短袖模板', templateNumber: 1 }], total: 1, nextCursor: null });
    }
    if (url.endsWith('/packs/9/videos')) {
      return json({ items: clips.map((clip, index) => ({ position: index + 1, asset: clip })), total: 2 });
    }
    throw new Error('Unexpected request: ' + url);
  }));
  const save = vi.fn(async () => undefined);
  render(<><TemplateEditor root="/tts" busy={false} close={vi.fn()} save={save} /><Toast.Provider /></>);
  const editor = await screen.findByRole('dialog', { name: '新建人物模板' });
  await user.click(within(editor).getByRole('button', { name: / 人物$/ }));
  await user.click(await screen.findByRole('option', { name: person.name }));
  await user.click(within(editor).getByRole('button', { name: /复用素材包/ }));
  await user.click(await screen.findByRole('option', { name: '短袖模板 / 模板1' }));

  expect(await within(editor).findByText('生成顺序 · 已选 2 段')).toBeVisible();
  expect(within(editor).getByLabelText('模板名称')).toHaveValue('短袖模板 / 模板1');
  await user.clear(within(editor).getByLabelText('模板名称'));
  await user.type(within(editor).getByLabelText('模板名称'), '短袖首版');
  await user.click(within(editor).getByRole('button', { name: '保存 2 段模板' }));
  expect(save).toHaveBeenCalledWith({ humanId: '1', name: '短袖首版', assetIds: ['11', '12'] });
});

it('keeps manual clip changes when a read retry refreshes pack data', async () => {
  const user = userEvent.setup();
  const clips = [asset('11', '分镜1.mp4'), asset('12', '分镜2.mp4')];
  let failPerson = false;
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.includes('/digital-humans?')) return json([person]);
    if (url.endsWith('/digital-humans/1?includePackVideos=true')) {
      return failPerson ? json({}, 503) : json({ ...person, assets: clips });
    }
    if (url.endsWith('/packs?digitalHumanId=1&limit=200')) {
      return json({ items: [{ packId: 9, name: '短袖模板 / 模板1', videoCount: 2, category: '短袖模板', templateNumber: 1 }], total: 1, nextCursor: null });
    }
    if (url.endsWith('/packs/9/videos')) {
      return json({ items: clips.map((clip, index) => ({ position: index + 1, asset: clip })), total: 2 });
    }
    throw new Error('Unexpected request: ' + url);
  }));
  render(<><TemplateEditor root="/tts" busy={false} close={vi.fn()} save={vi.fn()} /><Toast.Provider /></>);
  const editor = await screen.findByRole('dialog', { name: '新建人物模板' });
  await user.click(within(editor).getByRole('button', { name: / 人物$/ }));
  await user.click(await screen.findByRole('option', { name: person.name }));
  await user.click(within(editor).getByRole('button', { name: /复用素材包/ }));
  await user.click(await screen.findByRole('option', { name: '短袖模板 / 模板1' }));
  expect(await within(editor).findByText('生成顺序 · 已选 2 段')).toBeVisible();
  await user.click(within(editor).getByRole('button', { name: '下移 分镜1.mp4' }));
  const ordered = within(editor).getByRole('region', { name: '生成顺序 · 已选 2 段' });
  expect(within(ordered).getAllByRole('listitem')[0].textContent).toContain('分镜2.mp4');
  failPerson = true;
  await user.click(await within(editor).findByRole('button', { name: '刷新素材' }));
  expect(within(ordered).getAllByRole('listitem')[0].textContent).toContain('分镜2.mp4');
});

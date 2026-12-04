import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Toast, toastQueue } from '@heroui/react';
import { parse, stringify } from 'lossless-json';
import type { PageProps } from '../../shared/contracts';
import RuntimeConfigs from './index';
import type { Detail } from './contracts';

vi.mock('vanilla-jsoneditor', () => ({ Mode: { text: 'text', tree: 'tree' }, createJSONEditor: () => ({ updateProps: vi.fn(), destroy: async () => {} }) }));
const bootstrap: PageProps['bootstrap'] = { rootPath: '/tts', pageId: 'runtime-configs', navigation: [], releaseId: 'TEST', roleCapabilities: { readwrite: true, admin: false }, pageCapabilities: { runtimeConfigs: true, interceptConfigs: false, interceptStats: false, interceptRequests: false } };
const published = { entries: [{ enumType: 'TEST_status', enumValue: 'TEST_CODE', labelZh: 'TEST 已发布', sortOrder: 0 }] };
const draft = { entries: [{ ...published.entries[0], labelZh: 'TEST 草稿' }] };
const detail = { configKey: 'ui.enum_map.v1', displayName: 'TEST 枚举映射', publishedVersion: 1, hasDraft: true, updatedAt: '2026-12-03', publishedAt: '2026-12-03', retiredAt: null, jsonSchema: { type: 'object' }, draftPayload: draft, draftVersion: 3, publishedPayload: published };
const json = (data: unknown) => new Response(stringify(data), { status: 200 });
function api() {
  let current: Detail = { ...detail };
  const f = vi.fn(async (url: string, init: RequestInit) => {
    if (init.method === 'GET') return json(url.endsWith('/ui.enum_map.v1') ? current : { items: [current] });
    const body = parse(String(init.body)) as { payload: Record<string, unknown> };
    if (url.endsWith('/draft')) { current = { ...current, draftVersion: current.draftVersion + 1, draftPayload: body.payload, hasDraft: true }; return json(current); }
    if (url.endsWith('/publish')) { current = { ...current, publishedVersion: current.publishedVersion! + 1, draftVersion: current.draftVersion + 1, publishedPayload: body.payload, draftPayload: null, hasDraft: false }; return json({ configKey: current.configKey, publishedVersion: current.publishedVersion }); }
    return json({ configKey: current.configKey, draftVersion: current.draftVersion, publishedVersion: current.publishedVersion, hasChanges: true, publishedText: stringify(current.publishedPayload), candidateText: stringify(body.payload), sourceRevisionVersion: null });
  }); vi.stubGlobal('fetch', f); return f;
}
beforeEach(() => window.history.replaceState(null, '', '/tts/v2/pages/runtime-configs?configKey=ui.enum_map.v1'));
afterEach(() => { toastQueue.clear(); vi.unstubAllGlobals(); window.history.replaceState(null, '', '/'); });
describe('enum selection in runtime workflow', () => {
  it('loads a deep link, shows only published labels and edits the saved draft', async () => {
    const f = api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>);
    await screen.findByRole('region', { name: '当前生效枚举映射' });
    expect(screen.getByText('TEST 已发布')).toBeVisible();
    expect(screen.queryByText('TEST 草稿')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '继续编辑草稿' }));
    expect(await screen.findByText('TEST 草稿')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '编辑 TEST_status TEST_CODE' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByLabelText('中文标签'), { target: { value: 'TEST 新标签' } });
    fireEvent.submit(within(dialog).getByRole('form', { name: '枚举草稿条目' }));
    expect(f.mock.calls.filter(([, init]) => init.method !== 'GET')).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: '暂存草稿' }));
    await waitFor(() => expect(f.mock.calls.some(([url]) => url.endsWith('/draft'))).toBe(true));
    const write = f.mock.calls.find(([url]) => url.endsWith('/draft'))!;
    expect(String(write[1].body)).toContain('TEST 新标签');
    expect(f.mock.calls.some(([url]) => url.endsWith('/publish'))).toBe(false);
  });
  it('updates the URL on list selection and supports browser back and forward', async () => {
    window.history.replaceState(null, '', '/tts/v2/pages/runtime-configs');
    api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>);
    fireEvent.click(await screen.findByRole('button', { name: '打开配置 TEST 枚举映射' }));
    await screen.findByRole('region', { name: '当前生效枚举映射' });
    expect(window.location.search).toBe('?configKey=ui.enum_map.v1');
    act(() => window.history.back());
    await screen.findByRole('button', { name: '打开配置 TEST 枚举映射' });
    expect(window.location.search).toBe('');
    act(() => window.history.forward());
    await screen.findByRole('region', { name: '当前生效枚举映射' });
    expect(window.location.search).toBe('?configKey=ui.enum_map.v1');
  });
  it('keeps unsaved edits when browser back is cancelled', async () => {
    window.history.replaceState(null, '', '/tts/v2/pages/runtime-configs');
    api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>);
    fireEvent.click(await screen.findByRole('button', { name: '打开配置 TEST 枚举映射' }));
    fireEvent.click(await screen.findByRole('button', { name: '继续编辑草稿' }));
    fireEvent.click(screen.getByRole('button', { name: '移除 TEST_status TEST_CODE' }));
    act(() => window.history.back());
    const leave = await screen.findByRole('dialog');
    fireEvent.click(within(leave).getByRole('button', { name: '继续编辑' }));
    expect(window.location.search).toBe('?configKey=ui.enum_map.v1');
    expect(await screen.findByRole('button', { name: '撤销移除 TEST_status TEST_CODE' })).toBeVisible();
  });
  it('keeps removal undo through checking and returning to edit', async () => {
    api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>);
    fireEvent.click(await screen.findByRole('button', { name: '继续编辑草稿' }));
    fireEvent.click(screen.getByRole('button', { name: '移除 TEST_status TEST_CODE' }));
    fireEvent.click(screen.getByRole('button', { name: '检查变更' }));
    fireEvent.click(await screen.findByRole('button', { name: '返回修改' }));
    fireEvent.click(await screen.findByRole('button', { name: '撤销移除 TEST_status TEST_CODE' }));
    expect(await screen.findByText('TEST 草稿')).toBeVisible();
  });
  it('keeps removal undo through draft save, overview and resumed editing', async () => {
    api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>);
    fireEvent.click(await screen.findByRole('button', { name: '继续编辑草稿' }));
    fireEvent.click(screen.getByRole('button', { name: '移除 TEST_status TEST_CODE' }));
    fireEvent.click(screen.getByRole('button', { name: '暂存草稿' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '取消编辑' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: '取消编辑' }));
    fireEvent.click(await screen.findByRole('button', { name: '继续编辑草稿' }));
    fireEvent.click(await screen.findByRole('button', { name: '撤销移除 TEST_status TEST_CODE' }));
    expect(await screen.findByText('TEST 草稿')).toBeVisible();
  });
  it('clears removal undo after confirmed publication', async () => {
    api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>);
    fireEvent.click(await screen.findByRole('button', { name: '继续编辑草稿' }));
    fireEvent.click(screen.getByRole('button', { name: '移除 TEST_status TEST_CODE' }));
    fireEvent.click(screen.getByRole('button', { name: '检查变更' }));
    fireEvent.click(await screen.findByRole('button', { name: '确认发布' }));
    const edit = await screen.findByRole('button', { name: '修改配置' });
    await waitFor(() => expect(edit).toBeEnabled()); fireEvent.click(edit);
    expect(screen.queryByRole('region', { name: '待发布的移除' })).toBeNull();
  });
  it.each(['放弃修改并离开', '暂存并离开'])('completes browser back after %s without publishing', async (choice) => {
    window.history.replaceState(null, '', '/tts/v2/pages/runtime-configs');
    const f = api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>);
    fireEvent.click(await screen.findByRole('button', { name: '打开配置 TEST 枚举映射' }));
    fireEvent.click(await screen.findByRole('button', { name: '继续编辑草稿' }));
    fireEvent.click(screen.getByRole('button', { name: '移除 TEST_status TEST_CODE' }));
    act(() => window.history.back());
    const leave = await screen.findByRole('dialog');
    fireEvent.click(within(leave).getByRole('button', { name: choice }));
    await screen.findByRole('button', { name: '打开配置 TEST 枚举映射' });
    expect(window.location.search).toBe('');
    const writes = f.mock.calls.filter(([, init]) => init.method !== 'GET');
    expect(writes).toHaveLength(choice === '暂存并离开' ? 1 : 0);
    expect(writes.every(([url]) => url.endsWith('/draft'))).toBe(true);
  });
});

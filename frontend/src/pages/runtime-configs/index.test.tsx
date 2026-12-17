import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { parse, stringify } from 'lossless-json';
import type { PageProps } from '../../shared/contracts';
import RuntimeConfigs from './BusinessConfigs';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();
vi.mock('vanilla-jsoneditor', () => ({ Mode: { text: 'text', tree: 'tree' }, createJSONEditor: () => ({ updateProps: vi.fn(), destroy: async () => {} }) }));
const bootstrap: PageProps['bootstrap'] = { rootPath: '/tts', pageId: 'runtime-configs', navigation: [], releaseId: 'TEST', roleCapabilities: { readwrite: true, admin: false } };
const initial = { configKey: 'test.flags', displayName: 'TEST 配置', publishedVersion: 1, hasDraft: true, updatedAt: '2026-01-01', publishedAt: '2026-01-01', retiredAt: null, jsonSchema: { type: 'object' }, draftPayload: { enabled: false }, draftVersion: 3, publishedPayload: { enabled: true } };
const secret = { name: 'test_token', ref: 'secret://test_token', fingerprint: 'TEST_fingerprint', updatedAt: '2026-01-01', retiredAt: null };
const json = (data: unknown, status = 200, headers = {}) => new Response(stringify(data), { status, headers });
function api(command?: (url: string, init: RequestInit) => Promise<Response>, get?: (url: string) => Response | undefined) {
  const fetcher = vi.fn(async (url: string, init: RequestInit = {}) => {
    if (init?.method === 'GET') {
      const custom = get?.(url); if (custom) return custom;
      if (url.includes('/secrets')) return json({ items: [secret] });
      if (url.includes('/revisions')) return json({ items: [{ version: 1, payload: { enabled: true }, comment: 'TEST 历史', createdBy: 'TEST', createdAt: '2026-01-01' }] });
      return json(url.includes('/items/test.flags') ? initial : { items: [initial] });
    }
    if (command) return command(url, init);
    const body = parse(String(init?.body)) as { payload: Record<string, unknown>; expectedDraftVersion: number; sourceRevisionVersion?: number };
    if (url.endsWith('/preview')) return json({ configKey: initial.configKey, draftVersion: body.expectedDraftVersion, publishedVersion: 1, hasChanges: true, publishedText: '{"enabled":true}', candidateText: stringify(body.payload), sourceRevisionVersion: body.sourceRevisionVersion ?? null });
    if (url.endsWith('/draft')) return json({ ...initial, draftVersion: 4, draftPayload: body.payload });
    return json({ configKey: initial.configKey, publishedVersion: 2 });
  }); vi.stubGlobal('fetch', fetcher); return fetcher;
}
const writes = (f: ReturnType<typeof api>) => f.mock.calls.filter(([url, init]) => init?.method !== 'GET' && !url.endsWith('/preview'));
async function open() { fireEvent.click(await screen.findByRole('button', { name: '打开配置 TEST 配置' })); await screen.findByRole('button', { name: '继续编辑草稿' }); }
async function revealJsonText(label = '配置内容') {
  const editor = screen.getByRole('region', { name: label });
  if (!within(editor).queryByRole('textbox', { name: `${label} JSON 文本` })) {
    await userEvent.click(within(editor).getByRole('button', { name: new RegExp(`${label} 显示方式`) }));
    await userEvent.click(await screen.findByRole('option', { name: '纯文本' }));
  }
  return within(editor).getByRole('textbox', { name: `${label} JSON 文本` });
}
async function edit() { await open(); fireEvent.click(screen.getByRole('button', { name: '继续编辑草稿' })); await revealJsonText(); }
const text = () => screen.getByLabelText('配置内容 JSON 文本');
async function openHistory() { await userEvent.click(screen.getByRole('button', { name: '发布历史' })); }
async function review() { fireEvent.click(screen.getByRole('button', { name: '检查变更' })); await screen.findByRole('button', { name: '确认发布' }); }
beforeEach(() => { window.history.replaceState(null, '', '/tts/v2/pages/runtime-configs'); });
afterEach(() => { toastQueue.clear(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });
describe('runtime config guided workflow', () => {
  it('keeps missing lists distinct from successful empty lists', async () => {
    const fetcher = api();
    let finish!: (response: Response) => void;
    const hold = () => fetcher.mockImplementationOnce(() => new Promise<Response>(resolve => { finish = resolve; }));
    hold();
    render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>);
    expect(screen.queryByText(/暂无配置/)).toBeNull();
    await act(async () => finish(json({ items: [] })));
    expect(await screen.findByText(/暂无配置/)).toBeVisible();
    hold();
    await userEvent.click(screen.getByRole('button', { name: '管理凭证' }));
    expect(screen.queryByText('暂无凭证')).toBeNull();
    await act(async () => finish(json({}, 500)));
    await screen.findByText('读取未完成');
    expect(screen.queryByText('暂无凭证')).toBeNull();
    fetcher.mockResolvedValueOnce(json({ items: [] }));
    await userEvent.click(screen.getByRole('button', { name: '重试读取' }));
    expect(await screen.findByText('暂无凭证')).toBeVisible();
  });

  it('preserves a credential draft but blocks submission until names are reloaded', async () => {
    const fetcher = api();
    render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>);
    await screen.findByText('TEST 配置');
    await userEvent.click(screen.getByRole('button', { name: '管理凭证' }));
    await screen.findByText(secret.ref);
    await userEvent.click(screen.getByRole('button', { name: '新增凭证' }));
    fireEvent.change(screen.getByLabelText('凭证名称'), { target: { value: secret.name } });
    fireEvent.change(screen.getByLabelText('凭证明文'), { target: { value: 'TEST_draft' } });
    fetcher.mockResolvedValueOnce(json({}, 500));
    await userEvent.click(screen.getByRole('button', { name: '列表选项' }));
    await userEvent.click(screen.getByRole('menuitem', { name: '刷新列表' }));
    await screen.findByText('读取未完成');
    expect(screen.getByRole('button', { name: '加密保存新凭证' })).toBeDisabled();
    const form = screen.getByRole('form', { name: '凭证写入' });
    fireEvent.submit(form);
    expect(writes(fetcher)).toHaveLength(0);
    await userEvent.click(screen.getByRole('button', { name: '重试读取' }));
    await screen.findByText(secret.ref);
    expect(screen.getByLabelText('凭证明文')).toHaveValue('TEST_draft');
    fireEvent.submit(form);
    await screen.findByText(/名称已存在/);
    expect(writes(fetcher)).toHaveLength(0);
  });

  it('virtualizes the config list and renders only rows inside the viewport', async () => {
    const many = Array.from({ length: 500 }, (_, index) => ({ ...initial, configKey: `test.${index}`, displayName: `TEST 配置 ${index}` }));
    api(undefined, (url) => url.endsWith('/items') ? json({ items: many }) : undefined);
    render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>);
    const grid = await screen.findByRole('grid', { name: '运行配置' });
    expect(grid).toHaveAttribute('aria-rowcount', '501');
    expect(within(grid).getAllByRole('row').length).toBeLessThan(100);
    expect(within(grid).getByRole('button', { name: '打开配置 TEST 配置 0' })).toBeVisible();
    expect(within(grid).queryByRole('button', { name: '打开配置 TEST 配置 499' })).toBeNull();
  });
  it('virtualizes the revision history and renders only rows inside the viewport', async () => {
    const revisions = Array.from({ length: 500 }, (_, index) => ({ version: 500 - index, payload: {}, comment: 'TEST 历史', createdBy: 'TEST', createdAt: '2026-01-01' }));
    api(undefined, (url) => url.endsWith('/revisions') ? json({ items: revisions }) : undefined);
    render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>);
    await open(); await openHistory();
    const grid = await screen.findByRole('grid', { name: '发布历史' });
    expect(grid).toHaveAttribute('aria-rowcount', '501');
    expect(within(grid).getAllByRole('row').length).toBeLessThan(100);
    expect(within(grid).getByRole('button', { name: '查看 v500 内容' })).toBeVisible();
    expect(within(grid).queryByRole('button', { name: '查看 v1 内容' })).toBeNull();
  });
  it('virtualizes the credential list and renders only rows inside the viewport', async () => {
    const many = Array.from({ length: 500 }, (_, index) => ({ ...secret, name: `test_secret_${index}`, ref: `secret://test_secret_${index}` }));
    api(undefined, (url) => url.endsWith('/secrets') ? json({ items: many }) : undefined);
    render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>);
    await screen.findByText('TEST 配置');
    await userEvent.click(screen.getByRole('button', { name: '管理凭证' }));
    const grid = await screen.findByRole('grid', { name: '凭证元数据' });
    expect(grid).toHaveAttribute('aria-rowcount', '501');
    expect(within(grid).getAllByRole('row').length).toBeLessThan(100);
    expect(within(grid).getByText('secret://test_secret_0')).toBeVisible();
    expect(within(grid).queryByText('secret://test_secret_499')).toBeNull();
  });
  it('shows published content before editing without unrelated forms', async () => {
    api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await open(); expect(screen.queryByLabelText('配置内容 JSON 文本')).toBeNull(); expect(screen.queryByRole('form')).toBeNull(); fireEvent.click(screen.getByRole('button', { name: '继续编辑草稿' })); await revealJsonText(); expect(text()).not.toHaveAttribute('readonly'); expect(text()).toHaveValue('{\n  "enabled": false\n}');
  });
  it('checks without writes and confirms the exact lossless candidate in one command', async () => {
    const f = api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit(); fireEvent.change(text(), { target: { value: '{"zero":0,"absent":null,"id":9007199254740993}' } }); await review(); expect(writes(f)).toHaveLength(0); expect(screen.getByLabelText('增加和删除的内容')).toHaveTextContent('9007199254740993');
    fireEvent.click(screen.getByRole('button', { name: '返回修改' })); await revealJsonText(); expect(text()).toHaveValue('{"zero":0,"absent":null,"id":9007199254740993}'); await review(); fireEvent.change(screen.getByLabelText('发布说明'), { target: { value: 'TEST publish' } }); fireEvent.click(screen.getByRole('button', { name: '确认发布' }));
    await screen.findByText(/已发布为 v2/); expect(writes(f)).toHaveLength(1); const [url, init] = writes(f)[0]; expect(url).toBe('/tts/v2/config/runtime/items/test.flags/publish'); expect(init?.body).toContain('9007199254740993'); expect(init?.body).toContain('"expectedDraftVersion":3'); expect(init?.body).toContain('"expectedPublishedVersion":1'); expect(init?.body).toContain('TEST publish');
  });
  it('temporarily saves without publishing and checks the returned draft version', async () => {
    const f = api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit(); fireEvent.change(text(), { target: { value: '{"TEST":0}' } }); fireEvent.click(screen.getByRole('button', { name: '暂存草稿' })); await screen.findByText(/草稿已保存，尚未发布/); expect(writes(f)).toHaveLength(1); await review(); expect(f.mock.calls.find(([url]) => url.endsWith('/preview'))?.[1]?.body).toContain('"expectedDraftVersion":4');
  });
  it('keeps invalid JSON and sends no preview', async () => {
    const f = api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit(); fireEvent.change(text(), { target: { value: '{TEST invalid' } }); fireEvent.click(screen.getByRole('button', { name: '检查变更' })); await screen.findByText(/必须是有效 JSON 对象/); expect(text()).toHaveValue('{TEST invalid'); expect(f.mock.calls.some(([url]) => url.endsWith('/preview'))).toBe(false);
  });
  it('does not leave after a failed save and allows explicit discard', async () => {
    api(async () => json({}, 422)); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit(); fireEvent.change(text(), { target: { value: '{"TEST":true}' } }); fireEvent.click(screen.getByRole('button', { name: '取消编辑' })); const dialog = await screen.findByRole('dialog'); fireEvent.click(within(dialog).getByRole('button', { name: '暂存并离开' })); await screen.findByText('请检查标红的字段'); expect(text()).toHaveValue('{"TEST":true}'); expect(screen.getByRole('dialog')).toBeVisible(); fireEvent.click(within(dialog).getByRole('button', { name: '放弃修改并离开' })); await screen.findByRole('button', { name: '继续编辑草稿' });
  });
  it('uses historical content as input rather than directly publishing', async () => {
    const f = api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await open(); await openHistory(); fireEvent.click(await screen.findByRole('button', { name: '使用 v1 内容' })); await revealJsonText(); expect(text()).toHaveValue('{\n  "enabled": true\n}'); expect(writes(f)).toHaveLength(0); await review(); expect(f.mock.calls.find(([url]) => url.endsWith('/preview'))?.[1]?.body).toContain('"sourceRevisionVersion":1');
  });
  it('opens revision content in a scrollable modal instead of expanding the row', async () => {
    const f = api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await open(); await openHistory();
    fireEvent.click(await screen.findByRole('button', { name: '查看 v1 内容' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('heading', { name: 'v1 内容' })).toBeVisible();
    expect(within(dialog).getByText(/TEST 历史/)).toBeVisible();
    expect(within(dialog).getByLabelText('v1 配置内容')).toHaveTextContent('"enabled": true');
    fireEvent.click(within(dialog).getByRole('button', { name: '使用 v1 内容' }));
    await revealJsonText();
    expect(text()).toHaveValue('{\n  "enabled": true\n}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(writes(f)).toHaveLength(0);
  });
  it('obeys the server no-change decision', async () => {
    api(async () => json({ configKey: initial.configKey, draftVersion: 3, publishedVersion: 1, hasChanges: false, publishedText: '{}', candidateText: '{}', sourceRevisionVersion: null })); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit(); await review(); expect(screen.getByRole('button', { name: '确认发布' })).toBeDisabled(); expect(screen.getByText(/无需重复发布/)).toBeVisible();
  });
  it('preserves input during conflict and compares latest facts', async () => {
    api(async () => json({ detail: 'published version conflict; reload before publishing' }, 409)); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit(); fireEvent.change(text(), { target: { value: '{"TEST_mine":true}' } }); fireEvent.click(screen.getByRole('button', { name: '检查变更' })); await screen.findByText(/版本已变化/); fireEvent.click(screen.getByRole('button', { name: '查看最新内容' })); await screen.findByRole('region', { name: '最新服务端内容' }); expect(text()).toHaveValue('{"TEST_mine":true}');
  });
  it('does not replay unknown writes and requires another review after verification', async () => {
    const f = api(async (url, init) => url.endsWith('/preview') ? json({ configKey: initial.configKey, draftVersion: 3, publishedVersion: 1, hasChanges: true, publishedText: '{}', candidateText: stringify((parse(String(init.body)) as { payload: unknown }).payload), sourceRevisionVersion: null }) : json({}, 500));
    render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit();
    fireEvent.change(text(), { target: { value: '{"TEST_unknown":true}' } }); await review();
    fireEvent.click(screen.getByRole('button', { name: '确认发布' }));
    fireEvent.click(await screen.findByRole('button', { name: '查询核对' }));
    fireEvent.click(await screen.findByRole('button', { name: '我已核对，重新检查内容' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '检查变更' })).toBeEnabled());
    await revealJsonText(); expect(text()).toHaveValue('{"TEST_unknown":true}');
    expect(writes(f)).toHaveLength(1); expect(screen.queryByRole('button', { name: '确认发布' })).toBeNull();
    await review(); expect(writes(f)).toHaveLength(1);
  });
  it('prevents duplicate final commands', async () => {
    const f = api(async (url) => url.endsWith('/preview') ? json({ configKey: initial.configKey, draftVersion: 3, publishedVersion: 1, hasChanges: true, publishedText: '{}', candidateText: '{}', sourceRevisionVersion: null }) : new Promise<Response>(() => {})); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit(); await review(); const b = screen.getByRole('button', { name: '确认发布' }); fireEvent.click(b); fireEvent.click(b); await waitFor(() => expect(writes(f)).toHaveLength(1)); expect(b).toBeDisabled();
  });
  it('keeps creation fields after failure', async () => {
    api(async () => json({}, 422)); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); fireEvent.click(await screen.findByRole('button', { name: '新建配置' })); fireEvent.change(screen.getByLabelText('配置键'), { target: { value: 'test.new' } }); fireEvent.change(screen.getByLabelText('配置名称'), { target: { value: 'TEST new' } }); fireEvent.submit(screen.getByRole('form', { name: '创建配置' })); await screen.findByText('请检查标红的字段'); expect(screen.getByLabelText('配置键')).toHaveValue('test.new');
  });
  it('locks credential names on update, confirms and preserves unknown plaintext input', async () => {
    const f = api(async () => json({}, 500)); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); fireEvent.click(await screen.findByRole('button', { name: '管理凭证' })); fireEvent.click(await screen.findByRole('button', { name: '更新凭证 test_token' })); expect(screen.getByLabelText('凭证名称')).toBeDisabled(); fireEvent.change(screen.getByLabelText('凭证明文'), { target: { value: 'TEST_secret' } }); fireEvent.submit(screen.getByRole('form', { name: '凭证写入' })); fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: '确认更新凭证' })); await screen.findByText(/服务出错了，请稍后重试|网络已断开，请检查网络后重试|等待超时，请稍后重试|服务暂不可用，请稍后重试|服务暂时无响应，请稍后重试/); expect(screen.getByLabelText('凭证明文')).toHaveValue('TEST_secret'); expect(writes(f)).toHaveLength(1);
  });
  it('offers no plaintext draft on credential exit', async () => {
    api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); fireEvent.click(await screen.findByRole('button', { name: '管理凭证' })); fireEvent.click(await screen.findByRole('button', { name: '新增凭证' })); fireEvent.change(screen.getByLabelText('凭证明文'), { target: { value: 'TEST_secret' } }); fireEvent.click(screen.getByRole('button', { name: '返回配置列表' })); expect(within(await screen.findByRole('dialog')).queryByRole('button', { name: '暂存并离开' })).toBeNull();
  });
  it('makes no reads for readonly bootstrap', () => {
    const f = api(); render(<><RuntimeConfigs bootstrap={{ ...bootstrap, roleCapabilities: { readwrite: false, admin: false } }} /><Toast.Provider /></>); expect(screen.getByText(/没有运行配置的读写权限/)).toBeVisible(); expect(f).not.toHaveBeenCalled();
  });
  it('guards native leave only for unsaved edits', async () => {
    api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit(); let e = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(e); expect(e.defaultPrevented).toBe(false); fireEvent.change(text(), { target: { value: '{"TEST":1}' } }); await act(async () => {}); e = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(e); expect(e.defaultPrevented).toBe(true);
  });
  it('preserves configuration filtering independently of the credential archive filter', async () => {
    api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>);
    const manageSecrets = await screen.findByRole('button', { name: '管理凭证' });
    // The toolbar exists during the initial read; only an enabled control can
    // navigate. Clicking the disabled first-render button silently does nothing.
    await waitFor(() => expect(manageSecrets).toBeEnabled());
    fireEvent.click(manageSecrets);
    await waitFor(() => expect(screen.getByRole('button', { name: '列表选项' })).toBeEnabled());
    await userEvent.click(screen.getByRole('button', { name: '列表选项' }));
    await userEvent.click(screen.getByRole('menuitem', { name: '显示已归档凭证' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '列表选项' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: '返回配置列表' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '列表选项' })).toBeEnabled());
    await userEvent.click(screen.getByRole('button', { name: '列表选项' }));
    expect(screen.getByRole('menuitem', { name: '显示已停用配置' })).toBeVisible();
  });
  it('actually discards input before reopening an editor', async () => {
    api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit(); fireEvent.change(text(), { target: { value: '{"TEST_discard":1}' } });
    await review(); fireEvent.change(screen.getByLabelText('发布说明'), { target: { value: 'TEST discard comment' } }); fireEvent.click(screen.getByRole('button', { name: '返回修改' })); fireEvent.click(screen.getByRole('button', { name: '取消编辑' }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: '放弃修改并离开' })); fireEvent.click(await screen.findByRole('button', { name: '继续编辑草稿' }));
    await revealJsonText(); expect(text()).toHaveValue('{\n  "enabled": false\n}'); await review(); expect(screen.getByLabelText('发布说明')).toHaveValue('');
  });
  it('keeps independent create inputs during manual recovery even after visiting a config', async () => {
    const f = api(async () => json({}, 500), (url) => url.endsWith('/items/test.new') ? json({ detail: 'runtime config not found' }, 404) : undefined); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await open(); fireEvent.click(screen.getByRole('button', { name: '返回配置列表' })); fireEvent.click(await screen.findByRole('button', { name: '新建配置' }));
    fireEvent.change(screen.getByLabelText('配置键'), { target: { value: 'test.new' } }); fireEvent.change(screen.getByLabelText('配置名称'), { target: { value: 'TEST new' } }); fireEvent.submit(screen.getByRole('form', { name: '创建配置' }));
    fireEvent.click(await screen.findByRole('button', { name: '查询核对' }));
    await screen.findByRole('button', { name: '我已核对，重新检查内容' });
    expect(screen.getByRole('button', { name: '创建草稿' })).toBeDisabled();
    expect(screen.getByLabelText('配置键')).toHaveValue('test.new');
    expect(screen.queryByRole('button', { name: '继续编辑草稿' })).toBeNull();
    expect(writes(f)).toHaveLength(1);
});
  it('can leave a confirmed publication whose refresh failed without locking the list', async () => {
    let acknowledged = false;
    api(async (url) => {
      if (url.endsWith('/preview')) return json({ configKey: initial.configKey, draftVersion: 3, publishedVersion: 1, hasChanges: true, publishedText: '{}', candidateText: '{}', sourceRevisionVersion: null });
      acknowledged = true; return json({ configKey: initial.configKey, publishedVersion: 2 });
    }, (url) => acknowledged && url.endsWith('/items/test.flags') ? json({}, 503) : undefined);
    render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit(); await review(); fireEvent.click(screen.getByRole('button', { name: '确认发布' })); await screen.findByText(/发布为 v2 已确认，最新详情加载失败/);
    fireEvent.click(screen.getByRole('button', { name: '返回配置列表' })); await waitFor(() => expect(screen.getByRole('button', { name: '打开配置 TEST 配置' })).toBeEnabled()); expect(screen.getByRole('button', { name: '新建配置' })).toBeEnabled();
  });
  it.each([
    ['runtime_schema_invalid', '配置内容不符合校验规则'], ['runtime_secret_unavailable', '引用的凭证不存在'], ['runtime_business_invalid', '配置未通过业务规则校验'], ['runtime_source_rollout_invalid', '此历史版本带有已退役'], ['runtime_number_invalid', '配置包含无法存储的数字'],
  ])('shows controlled corrective feedback for %s', async (code, message) => {
    api(async () => json({ detail: { code, rawSecret: 'TEST_do_not_show' } }, 422)); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit(); fireEvent.click(screen.getByRole('button', { name: '检查变更' })); await screen.findByText(new RegExp(message)); expect(screen.queryByText('TEST_do_not_show')).toBeNull(); expect(text()).toHaveValue('{\n  "enabled": false\n}');
  });
  it('locks leaving throughout historical validation and the following save', async () => {
    let resolve!: (response: Response) => void;
    const validation = new Promise<Response>((done) => { resolve = done; });
    const f = api(async (url, init) => url.endsWith('/preview') ? validation : json({ ...initial, draftVersion: 4, draftPayload: (parse(String(init.body)) as { payload: unknown }).payload }));
    render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await open();
    await openHistory();
    fireEvent.click(await screen.findByRole('button', { name: '使用 v1 内容' }));
    fireEvent.click(screen.getByRole('button', { name: '取消编辑' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: '暂存并离开' }));
    await waitFor(() => expect(f.mock.calls.some(([url]) => url.endsWith('/preview'))).toBe(true));
    const discard = within(dialog).getByRole('button', { name: '放弃修改并离开' });
    const locked = discard.hasAttribute('disabled');
    fireEvent.click(discard);
    await userEvent.keyboard('{Escape}');
    const remainedOpen = screen.queryByRole('dialog') !== null;
    await act(async () => resolve(json({ configKey: initial.configKey, draftVersion: 3, publishedVersion: 1, hasChanges: false, publishedText: '{"enabled":true}', candidateText: '{"enabled":true}', sourceRevisionVersion: 1 })));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(locked).toBe(true); expect(remainedOpen).toBe(true); expect(writes(f)).toHaveLength(1);
    expect(writes(f)[0][0]).toMatch(/\/draft$/);
  });
  it('retries the failed detail request rather than refreshing the list', async () => {
    let attempts = 0;
    const f = api(undefined, (url) => url.endsWith('/items/test.flags') && ++attempts === 1 ? json({}, 503) : undefined);
    render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>);
    fireEvent.click(await screen.findByRole('button', { name: '打开配置 TEST 配置' }));
    fireEvent.click(await screen.findByRole('button', { name: '重试读取' }));
    await screen.findByRole('button', { name: '继续编辑草稿' });
    expect(attempts).toBe(2); expect(screen.queryByText(/读取或检查失败/)).toBeNull(); expect(writes(f)).toHaveLength(0);
  });
  it('retries schema inference and delivers its result to the creation form', async () => {
    let attempts = 0;
    const f = api(async () => ++attempts === 1 ? json({}, 503) : json({ jsonSchema: { type: 'object', title: 'TEST retry' } }));
    render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>);
    fireEvent.click(await screen.findByRole('button', { name: '新建配置' }));
    await userEvent.click(screen.getByRole('button', { name: '高级选项：校验规则 Schema' }));
    fireEvent.click(screen.getByRole('button', { name: '预览自动校验规则' }));
    fireEvent.click(await screen.findByRole('button', { name: '重试读取' }));
    await screen.findByText('校验规则预览已更新');
    await revealJsonText('新配置 Schema'); expect(screen.getByLabelText('新配置 Schema JSON 文本')).toHaveValue('{\n  "type": "object",\n  "title": "TEST retry"\n}');
    expect(attempts).toBe(2); expect(writes(f)).toHaveLength(0);
  });
  it('retries history loading and clears retries when leaving that context', async () => {
    let attempts = 0;
    const f = api(undefined, (url) => url.endsWith('/revisions') && ++attempts % 2 === 1 ? json({}, 503) : undefined);
    render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await open();
    await openHistory();
    fireEvent.click(await screen.findByRole('button', { name: '重试读取' }));
    await screen.findByRole('button', { name: '使用 v1 内容' });
    expect(attempts).toBe(2);
    fireEvent.click(screen.getByRole('button', { name: '返回配置概览' }));
    await openHistory();
    await screen.findByRole('button', { name: '重试读取' });
    fireEvent.click(screen.getByRole('button', { name: '返回配置列表' }));
    await screen.findByRole('button', { name: '新建配置' });
    expect(screen.queryByRole('button', { name: '重试读取' })).toBeNull(); expect(writes(f)).toHaveLength(0);
  });
  it('retries publication review but invalidates that retry when its input changes', async () => {
    let attempts = 0;
    const f = api(async (_url, init) => ++attempts % 2 === 1 ? json({}, 503) : json({ configKey: initial.configKey, draftVersion: 3, publishedVersion: 1, hasChanges: true, publishedText: '{}', candidateText: stringify((parse(String(init.body)) as { payload: unknown }).payload), sourceRevisionVersion: null }));
    render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit();
    fireEvent.click(screen.getByRole('button', { name: '检查变更' }));
    fireEvent.click(await screen.findByRole('button', { name: '重试读取' }));
    await screen.findByRole('button', { name: '确认发布' });
    fireEvent.click(screen.getByRole('button', { name: '返回修改' }));
    await revealJsonText();
    fireEvent.click(screen.getByRole('button', { name: '检查变更' }));
    await screen.findByRole('button', { name: '重试读取' });
    fireEvent.change(text(), { target: { value: '{"TEST_changed":true}' } });
    expect(screen.queryByRole('button', { name: '重试读取' })).toBeNull(); expect(writes(f)).toHaveLength(0);
  });
  it('keeps the list after verifying an abandoned creation instead of reopening an unrelated config', async () => {
    const f = api(async () => json({}, 500), (url) => url.endsWith('/items/test.new') ? json({ detail: 'runtime config not found' }, 404) : undefined);
    render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await open();
    fireEvent.click(screen.getByRole('button', { name: '返回配置列表' }));
    fireEvent.click(await screen.findByRole('button', { name: '新建配置' }));
    fireEvent.change(screen.getByLabelText('配置键'), { target: { value: 'test.new' } });
    fireEvent.change(screen.getByLabelText('配置名称'), { target: { value: 'TEST new' } });
    fireEvent.submit(screen.getByRole('form', { name: '创建配置' })); await screen.findByText(/服务出错了，请稍后重试|网络已断开，请检查网络后重试|等待超时，请稍后重试|服务暂不可用，请稍后重试|服务暂时无响应，请稍后重试/);
    fireEvent.click(screen.getByRole('button', { name: '返回配置列表' }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: '放弃修改并离开' }));
    fireEvent.click(await screen.findByRole('button', { name: '查询核对' }));
    fireEvent.click(await screen.findByRole('button', { name: '我已核对，重新检查内容' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '新建配置' })).toBeEnabled());
    expect(screen.queryByRole('button', { name: '继续编辑草稿' })).toBeNull();
    expect(writes(f)).toHaveLength(1);
  });
  it('offers discard rather than saving when only the local publication comment changed', async () => {
    const f = api(); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit(); await review();
    fireEvent.change(screen.getByLabelText('发布说明'), { target: { value: 'TEST comment only' } });
    fireEvent.click(screen.getByRole('button', { name: '返回修改' }));
    fireEvent.click(screen.getByRole('button', { name: '取消编辑' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).queryByRole('button', { name: '暂存并离开' })).toBeNull();
    expect(within(dialog).getByText(/发布说明不会随草稿保存/)).toBeVisible();
    expect(writes(f)).toHaveLength(0);
  });
  it('shows canonical acknowledged content and preserves publication success when refresh fails', async () => {
    const raw = '{"ratio":0.123456789012345678901}';
    const canonical = '{\n  "ratio": 0.12345678901234568\n}';
    let published = false; let failRefresh = true;
    const f = api(async (url) => {
      if (url.endsWith('/preview')) return json({ configKey: initial.configKey, draftVersion: 3, publishedVersion: 1, hasChanges: true, publishedText: '{}', candidateText: canonical, sourceRevisionVersion: null });
      published = true; return json({ configKey: initial.configKey, publishedVersion: 2 });
    }, (url) => published && url.endsWith('/items/test.flags') ? failRefresh ? json({}, 503) : json({ ...initial, draftVersion: 4, publishedVersion: 2, hasDraft: false, draftPayload: null, publishedPayload: parse(canonical) }) : undefined);
    render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit();
    fireEvent.change(text(), { target: { value: raw } }); await review();
    fireEvent.click(screen.getByRole('button', { name: '确认发布' }));
    await screen.findByText(/发布为 v2 已确认，最新详情加载失败/);
    await revealJsonText('当前生效内容'); expect(screen.getByLabelText('当前生效内容 JSON 文本')).toHaveValue(canonical);
    expect(screen.queryByText(/没有发出写入操作/)).toBeNull(); expect(screen.getByText(/已发布为 v2/)).toBeVisible();
    failRefresh = false; fireEvent.click(screen.getByRole('button', { name: '重试读取' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '修改配置' })).toBeEnabled());
    expect(screen.queryByText(/读取或检查失败|最新详情加载失败/)).toBeNull(); expect(writes(f)).toHaveLength(1);
  });
  it('keeps leave-dialog input and requires reconciliation after an uncertain save', async () => {
    api(async () => json({}, 500)); render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit();
    fireEvent.change(text(), { target: { value: '{"TEST_retained":true}' } });
    fireEvent.click(screen.getByRole('button', { name: '取消编辑' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: '暂存并离开' }));
    await screen.findByText(/服务出错了，请稍后重试|网络已断开，请检查网络后重试|等待超时，请稍后重试|服务暂不可用，请稍后重试|服务暂时无响应，请稍后重试/);
    expect(within(dialog).getByRole('button', { name: '查询核对' })).toBeEnabled();
    expect(within(dialog).getByRole('button', { name: '暂存并离开' })).toBeDisabled();
    fireEvent.click(within(dialog).getByRole('button', { name: '继续编辑' }));
    expect(text()).toHaveValue('{"TEST_retained":true}');
  });
  it.each(['[]', 'TEST invalid JSON'])('refuses malformed canonical candidate %s before enabling publication', async (candidateText) => {
    const f = api(async () => json({ configKey: initial.configKey, draftVersion: 3, publishedVersion: 1, hasChanges: true, publishedText: '{}', candidateText, sourceRevisionVersion: null }));
    render(<><RuntimeConfigs bootstrap={bootstrap} /><Toast.Provider /></>); await edit();
    fireEvent.click(screen.getByRole('button', { name: '检查变更' }));
    await screen.findByText('读取或检查失败，请手动重试。');
    expect(screen.queryByRole('button', { name: '确认发布' })).toBeNull(); expect(writes(f)).toHaveLength(0);
    expect(text()).toHaveValue('{\n  "enabled": false\n}');
  });
});

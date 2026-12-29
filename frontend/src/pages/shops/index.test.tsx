import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

const modulePath = './index';
const props: PageProps = { bootstrap: { rootPath: '/tts', pageId: 'shops', navigation: [], releaseId: 'TEST', roleCapabilities: { readwrite: true, admin: false } } };
const shop = { id: 41, platform: 'tiktok', shop_id: '90071992547409931234567', account_name: 'TEST_name', shop_alias: null, region: null, seller_type: null, status: 'active', opened_date: null, credential_id: null, service_id: 'TEST_svc', app_credentials_configured: true };
const savedApp = 'App 配置已保存';
const json = (value: unknown, status = 200, headers = {}) => new Response(JSON.stringify(value), { status, headers });
type Command = { url: string; init: RequestInit };

function api(command: (url: string, init: RequestInit) => Promise<Response>, total = 502) {
  const fetcher = vi.fn((url: string, init: RequestInit) => url.includes('/v2/commerce/channel-accounts?')
    ? Promise.resolve(json([shop], 200, { 'X-Total-Count': String(total) })) : command(url, init));
  vi.stubGlobal('fetch', fetcher);
  return fetcher;
}
async function mount(bootstrap = props.bootstrap) {
  const { default: Shops } = await import(modulePath);
  return render(<><Shops bootstrap={bootstrap} /><Toast.Provider /></>);
}
async function openRegister(user: ReturnType<typeof userEvent.setup>) {
  await screen.findByText(shop.shop_id);
  await user.click(screen.getByRole('button', { name: '手工补录' }));
  return screen.getByRole('dialog');
}
async function fillRegister(user: ReturnType<typeof userEvent.setup>, dialog: HTMLElement) {
  await user.click(within(dialog).getByRole('textbox', { name: '店铺 ID' }));
  await user.paste(shop.shop_id);
}
async function openApp(user: ReturnType<typeof userEvent.setup>) {
  await screen.findByText(shop.shop_id);
  await user.click(screen.getByRole('button', { name: '配置 App' }));
  return screen.getByRole('dialog');
}
async function fillApp(user: ReturnType<typeof userEvent.setup>, dialog: HTMLElement, secret = 'TEST_secret') {
  await user.click(within(dialog).getByLabelText('App Key', { exact: true }));
  await user.paste('TEST_key');
  await user.click(within(dialog).getByLabelText('App Secret', { exact: true }));
  await user.paste(secret);
}
const save = (dialog: HTMLElement) => within(dialog).getByRole('button', { name: /^保存(?:中…)?$/ });
// Charge the one-time real module load to setup, including single-case reruns.
// Every interaction still runs with the normal 5s budget and file isolation.
beforeAll(async () => { await import(modulePath); });
afterEach(() => { toastQueue.clear(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers(); });

describe('shops content', () => {
  it.each([undefined, { readwrite: false, admin: false }, { readwrite: false, admin: true }])('fails closed on missing/readonly hints without inventing a hierarchy %#', async (roleCapabilities) => {
    const fetcher = api(async () => { throw new Error('TEST no commands expected'); });
    await mount({ ...props.bootstrap, roleCapabilities }); await screen.findByText(shop.shop_id);
    for (const name of ['手工补录', '编辑信息', '配置 App', '获取授权链接']) expect(screen.getByRole('button', { name })).toBeDisabled();
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it('uses the paginated management view and keeps App configuration separate from authorization', async () => {
    const fetcher = api(async () => { throw new Error('TEST no command'); });
    await mount(); expect(await screen.findByText(shop.shop_id)).toBeVisible();
    expect(screen.getByText(/已登记 502 家店铺/)).toBeVisible();
    const table = within(screen.getByRole('region', { name: '店铺表格' }));
    expect(table.getByText('已配置', { exact: true })).toBeVisible();
    expect(table.getByText('未授权', { exact: true })).toBeVisible();
    expect(screen.getByText('未填开店日期')).toBeVisible();
    expect(fetcher.mock.calls[0][0]).toBe('/tts/v2/commerce/channel-accounts?platform=tiktok&view=management&limit=50&offset=0');
    expect(fetcher.mock.calls.some(([url]) => url.includes('/auth/me') || url.includes('/unregistered'))).toBe(false);
  });

  it('虚拟化只渲染可视窗口内的店铺行', async () => {
    const manyShops = Array.from({ length: 50 }, (_, index) => ({ ...shop, id: index + 1, shop_id: `TEST_shop_${index}` }));
    vi.stubGlobal('fetch', vi.fn(async () => json(manyShops, 200, { 'X-Total-Count': '50' })));
    await mount();
    const grid = await screen.findByRole('grid', { name: '店铺接入列表' });
    expect(grid).toHaveAttribute('aria-rowcount', '51');
    expect(within(grid).getAllByRole('row').length).toBeLessThan(50);
    expect(within(grid).getByText('TEST_shop_0')).toBeVisible();
    expect(within(grid).queryByText('TEST_shop_49')).toBeNull();
  });

  it('drops the old empty result during a new search and after a failed read', async () => {
    const user = userEvent.setup({ delay: null });
    let finish!: (response: Response) => void;
    const fetcher = api(async () => json({}));
    fetcher.mockResolvedValueOnce(json([]));
    await mount();
    await screen.findByText(/没有符合条件的店铺/);
    fetcher.mockImplementationOnce(() => new Promise<Response>(resolve => { finish = resolve; }));
    await user.type(screen.getByRole('searchbox', { name: '店铺搜索' }), 'TEST');
    await user.click(screen.getByRole('button', { name: '搜索' }));
    await waitFor(() => expect(finish).toBeDefined());
    expect(screen.queryByText(/没有符合条件的店铺/)).toBeNull();
    await act(async () => finish(json({}, 500)));
    await screen.findByText('列表读取失败');
    expect(screen.queryByText(/没有符合条件的店铺/)).toBeNull();
    await user.click(screen.getByRole('button', { name: '搜索' }));
    expect(await screen.findByText(shop.shop_id)).toBeVisible();
  });

  it('sends the selected source, App and OAuth filters and clears them with the search on reset', async () => {
    // The management-view test keeps the 502-total pagination fixture.
    const fetcher = api(async () => { throw new Error('TEST no commands'); }, 1);
    const user = userEvent.setup({ delay: null }); await mount(); await screen.findByText(shop.shop_id);
    const filters = within(screen.getByLabelText('店铺筛选'));
    const source = filters.getByRole('button', { name: '全部来源 发现来源' });
    const app = filters.getByRole('button', { name: '全部配置 App 配置' });
    const oauth = filters.getByRole('button', { name: '全部授权状态 OAuth 授权' });
    const search = filters.getByRole('searchbox', { name: '店铺搜索' });
    const reset = filters.getByRole('button', { name: '重置' });
    await user.click(source);
    await user.click(await screen.findByRole('option', { name: 'Ads 插件' }));
    await user.click(app);
    await user.keyboard('{ArrowDown}{Enter}');
    await user.click(oauth);
    await user.click(await screen.findByRole('option', { name: '需重新授权' }));
    await user.click(search);
    await user.paste('TEST_query');
    await user.keyboard('{Enter}');
    await waitFor(() => {
      const query = new URL(fetcher.mock.calls.at(-1)![0], 'https://test.invalid').searchParams;
      expect(Object.fromEntries(query)).toMatchObject({ platform: 'tiktok', view: 'management', offset: '0', q: 'TEST_query', source: 'ads-data-sync', app_state: 'configured', auth_state: 'reauthorize' });
    });
    await user.click(reset);
    await waitFor(() => expect(fetcher.mock.calls.at(-1)![0]).toBe('/tts/v2/commerce/channel-accounts?platform=tiktok&view=management&limit=50&offset=0'));
    expect(search).toBeInTheDocument(); expect(search).toHaveValue('');
  });

  it('registers metadata once under repeated submit without sending App credentials', async () => {
    let release!: (response: Response) => void; const commands: Command[] = [];
    api((url, init) => { commands.push({ url, init }); return new Promise((resolve) => { release = resolve; }); });
    const user = userEvent.setup({ delay: null }); await mount(); const dialog = await openRegister(user); await fillRegister(user, dialog);
    expect(within(dialog).queryByLabelText('Service ID', { exact: true })).toBeNull();
    expect(within(dialog).queryByLabelText('App Secret', { exact: true })).toBeNull();
    const form = within(dialog).getByRole('form', { name: '店铺表单' }); fireEvent.submit(form); fireEvent.submit(form);
    expect(commands).toHaveLength(1); expect(commands[0].url).toBe('/tts/v2/admin/shops/register');
    expect(JSON.parse(commands[0].init.body as string)).toEqual({ platform: 'tiktok', shop_id: shop.shop_id });
    expect(new Headers(commands[0].init.headers).get('X-Requested-With')).toBe('tts-erp');
    expect(commands[0].init.credentials).toBe('same-origin'); expect(save(dialog)).toBeDisabled();
    await act(async () => release(json({ created: false, shop })));
    expect(await screen.findByText('店铺信息已保存')).toBeVisible(); expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('saves an App pair only once and never echoes a previously stored secret', async () => {
    let release!: (response: Response) => void; const commands: Command[] = [];
    api((url, init) => { commands.push({ url, init }); return new Promise((resolve) => { release = resolve; }); });
    const user = userEvent.setup({ delay: null }); await mount(); let dialog = await openApp(user);
    expect(within(dialog).getByLabelText('App Key', { exact: true })).toHaveValue('');
    expect(within(dialog).getByLabelText('App Secret', { exact: true })).toHaveValue('');
    await fillApp(user, dialog);
    const form = within(dialog).getByRole('form', { name: '店铺表单' }); fireEvent.submit(form); fireEvent.submit(form);
    expect(commands).toHaveLength(1); expect(commands[0].url).toBe('/tts/v2/admin/shops/41');
    expect(commands[0].init.method).toBe('PATCH');
    expect(JSON.parse(commands[0].init.body as string)).toEqual({ service_id: 'TEST_svc', app_key: 'TEST_key', app_secret: 'TEST_secret' });
    expect(new Headers(commands[0].init.headers).get('X-Requested-With')).toBe('tts-erp');
    expect(commands[0].init.credentials).toBe('same-origin'); expect(save(dialog)).toBeDisabled();
    await act(async () => release(json({ shop: { ...shop, app_secret: 'TEST_SERVER_SECRET' } })));
    await screen.findByText(savedApp); expect(screen.queryByRole('dialog')).toBeNull();
    dialog = await openApp(user);
    expect(within(dialog).getByLabelText('App Secret', { exact: true })).toHaveValue('');
    expect(document.body.textContent).not.toContain('TEST_SERVER_SECRET');
  });

  it.each([422, 409, 403, 500])('retains App secrets and fields on HTTP %s without raw error rendering or replay', async (status) => {
    let commands = 0; api(async () => { commands++; return json({ detail: [{ loc: ['body', 'app_secret'], type: 'value_error', msg: 'TEST_ECHO_SECRET', input: 'TEST_ECHO_SECRET' }] }, status); });
    const user = userEvent.setup({ delay: null }); await mount(); const dialog = await openApp(user); await fillApp(user, dialog);
    await user.click(save(dialog)); await screen.findByText(status === 500 ? '服务出错了，请稍后重试' : ({403:'没有权限执行此操作',409:'数据已变化，请刷新后确认再提交',422:'请检查标红的字段',429:'操作太频繁'}[status] ?? new RegExp('HTTP ' + status)));
    expect(within(dialog).getByLabelText('App Secret', { exact: true })).toHaveValue('TEST_secret');
    expect(within(dialog).getByLabelText('App Key', { exact: true })).toHaveValue('TEST_key');
    expect(document.body.textContent).not.toContain('TEST_ECHO_SECRET'); expect(commands).toBe(1);
    expect(screen.queryByText(savedApp)).toBeNull();
  });

  it('invalidates a registration field-error snapshot so successive corrections can submit again', async () => {
    let writes = 0; const regions: string[] = [];
    api(async (_url, init) => {
      regions.push(JSON.parse(init.body as string).region);
      return ++writes < 3 ? json({ detail: [{ loc: ['body', 'region'], type: 'string_too_long' }] }, 422) : json({ created: false, shop });
    }, 1);
    const user = userEvent.setup({ delay: null }); await mount(); const dialog = await openRegister(user); await fillRegister(user, dialog);
    const content = within(dialog);
    const field = content.getByRole('textbox', { name: '区域' });
    const shopId = content.getByRole('textbox', { name: '店铺 ID' });
    const submit = save(dialog);
    await user.click(field); await user.paste('VN');
    await user.click(submit); await screen.findByText('请检查标红的字段'); expect(field).toBeInvalid();
    for (const value of ['TH', 'VN']) {
      await user.clear(field); await user.paste(value); expect(field).toBeValid();
      expect(shopId).toBeInTheDocument(); expect(shopId).toHaveValue(shop.shop_id);
      await user.click(submit);
      if (writes < 3) { await screen.findByText('请检查标红的字段'); expect(field).toBeInvalid(); }
    }
    await screen.findByText('店铺信息已保存'); expect(writes).toBe(3);
    expect(regions).toEqual(['VN', 'TH', 'VN']);
  });

  it.each(['2026-10-24', ''])('edits alias and opening date by internal PK, including explicit clear-to-null %s', async (openedDate) => {
    const commands: Command[] = []; api(async (url, init) => { commands.push({ url, init }); return json({ shop: { ...shop, opened_date: openedDate || null } }); });
    const user = userEvent.setup({ delay: null }); await mount(); await screen.findByText(shop.shop_id); await user.click(screen.getByRole('button', { name: '编辑信息' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).queryByRole('textbox', { name: '店铺名称' })).toBeNull();
    expect(within(dialog).queryByRole('textbox', { name: '区域' })).toBeNull();
    const alias = within(dialog).getByRole('textbox', { name: '店铺别名' });
    fireEvent.change(alias, { target: { value: '  TEST_alias  ' } });
    fireEvent.change(within(dialog).getByLabelText('开店日期', { exact: true }), { target: { value: openedDate } });
    await user.click(save(dialog)); await screen.findByText('店铺信息已保存');
    expect(commands).toHaveLength(1); expect(commands[0].url).toBe('/tts/v2/admin/shops/41');
    expect(commands[0].init.method).toBe('PATCH');
    expect(JSON.parse(commands[0].init.body as string)).toEqual({ shop_alias: 'TEST_alias', opened_date: openedDate || null });
  });

  it('shows a saved alias while retaining the synced shop name and clears it from edit', async () => {
    const aliased = { ...shop, shop_alias: 'TEST_alias' };
    let current: typeof aliased | typeof shop = aliased;
    const fetcher = vi.fn((url: string, init: RequestInit) => {
      if (url.includes('/v2/commerce/channel-accounts?')) return Promise.resolve(json([current], 200, { 'X-Total-Count': '1' }));
      current = { ...aliased, shop_alias: null };
      return Promise.resolve(json({ shop: current }));
    });
    vi.stubGlobal('fetch', fetcher);
    const user = userEvent.setup({ delay: null }); await mount();
    expect(await screen.findByText('TEST_alias')).toBeVisible();
    expect(screen.getByText('店铺名称：TEST_name')).toBeVisible();
    await user.click(screen.getByRole('button', { name: '编辑信息' }));
    const dialog = screen.getByRole('dialog');
    const alias = within(dialog).getByRole('textbox', { name: '店铺别名' });
    expect(alias).toHaveValue('TEST_alias');
    await user.clear(alias); await user.click(save(dialog));
    await screen.findByText('店铺信息已保存');
    await waitFor(() => expect(screen.getByText('TEST_name', { exact: true })).toBeVisible());
    expect(screen.queryByText('店铺名称：TEST_name')).toBeNull();
    const patch = fetcher.mock.calls.find(([url, init]) => url.includes('/v2/admin/shops/') && init.method === 'PATCH');
    expect(JSON.parse(patch![1].body as string)).toMatchObject({ shop_alias: null });
  });

  it('mints OAuth only for an explicit target shop and copies only on a separate user action', async () => {
    const commands: Command[] = []; api(async (url, init) => { commands.push({ url, init }); return json({ authorize_url: 'https://services.tiktokshop.com/open/authorize?state=TEST_one', state_expires_at: '2026-10-24T20:00:00+00:00' }); });
    const user = userEvent.setup({ delay: null }); const copy = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    await mount(); await screen.findByText(shop.shop_id); expect(commands).toHaveLength(0);
    await user.click(screen.getByRole('button', { name: '获取授权链接' }));
    const dialog = await screen.findByRole('dialog');
    const link = within(dialog).getByRole('link', { name: '打开授权页面' });
    expect(link).toHaveAttribute('href', 'https://services.tiktokshop.com/open/authorize?state=TEST_one');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer'); expect(copy).not.toHaveBeenCalled();
    expect(commands).toHaveLength(1); expect(commands[0].url).toBe('/tts/v2/oauth/tiktok/authorize?format=json&shop_pk=41');
    expect(commands[0].init.method).toBe('GET');
    expect(within(dialog).getByText(/店铺 .*Service TEST_svc/)).toBeVisible();
    await user.click(within(dialog).getByRole('button', { name: '复制链接' }));
    await screen.findByText('授权链接已复制'); expect(copy).toHaveBeenCalledWith('https://services.tiktokshop.com/open/authorize?state=TEST_one');
  });

  it('clears explicitly discarded App input and keeps readwrite App management available', async () => {
    api(async () => json({}, 403)); const user = userEvent.setup({ delay: null }); await mount(); let dialog = await openApp(user);
    expect(within(dialog).getByText(/配置仅用于当前店铺/)).toBeVisible();
    await user.type(within(dialog).getByLabelText('App Secret', { exact: true }), 'TEST_cancel');
    await user.click(within(dialog).getByRole('button', { name: '取消' }));
    let confirmation = screen.getByRole('dialog', { name: '放弃本次尚未保存的修改？' });
    await user.click(within(confirmation).getByRole('button', { name: '继续编辑' }));
    expect(within(dialog).getByLabelText('App Secret', { exact: true })).toHaveValue('TEST_cancel');
    await user.click(within(dialog).getByRole('button', { name: '取消' }));
    confirmation = screen.getByRole('dialog', { name: '放弃本次尚未保存的修改？' });
    await user.click(within(confirmation).getByRole('button', { name: '放弃修改' }));
    dialog = await openApp(user); expect(within(dialog).getByLabelText('App Secret', { exact: true })).toHaveValue('');
  });

  it('keeps cancellation and App draft editing available during Retry-After without replaying', async () => {
    let commands = 0; api(async () => { commands++; return json({}, 429, { 'Retry-After': '600' }); });
    const user = userEvent.setup({ delay: null }); const view = await mount(); const dialog = await openApp(user); await fillApp(user, dialog);
    await user.click(save(dialog)); await screen.findByText(/操作太频繁/);
    expect(save(dialog)).toBeDisabled(); expect(within(dialog).getByRole('button', { name: '取消' })).toBeEnabled();
    expect(within(dialog).getByLabelText('App Secret', { exact: true })).toBeEnabled();
    expect(commands).toBe(1); view.unmount();
  });

  it('fails closed if write hints disappear while a draft is open without trapping cancellation', async () => {
    let commands = 0; api(async () => { commands++; return json({ created: true, shop }); });
    const user = userEvent.setup({ delay: null }); const view = await mount(); const dialog = await openRegister(user);
    const { default: Shops } = await import(modulePath); view.rerender(<><Shops bootstrap={{ ...props.bootstrap, roleCapabilities: undefined }} /><Toast.Provider /></>);
    expect(save(dialog)).toBeDisabled(); expect(within(dialog).getByRole('button', { name: '取消' })).toBeEnabled(); expect(commands).toBe(0);
  });

  it('clears correlated App pair errors when the draft returns to keeping the existing pair', async () => {
    const commands: Command[] = []; api(async (url, init) => { commands.push({ url, init }); return json({ shop }); });
    const user = userEvent.setup({ delay: null }); await mount(); const dialog = await openApp(user);
    const key = within(dialog).getByLabelText('App Key', { exact: true }); const secret = within(dialog).getByLabelText('App Secret', { exact: true });
    await user.type(key, 'TEST_half'); await user.click(save(dialog));
    expect((await screen.findByText('请成对填写 App Key 和 App Secret')).closest('[data-slot="toast"]')).toHaveTextContent('请成对填写');
    expect(secret).toBeInvalid(); expect(commands).toHaveLength(0);
    expect(key).toHaveValue('TEST_half');
    await user.clear(key); expect(secret).toBeValid();
    await user.click(save(dialog)); await screen.findByText(savedApp);
    expect(commands).toHaveLength(1); expect(JSON.parse(commands[0].init.body as string)).toEqual({ service_id: 'TEST_svc' });
  });

  it.each(['network', 'malformed-success'])('retains App input and never replays an unknown %s result', async (mode) => {
    let commands = 0; api(async () => { commands++; if (mode === 'network') throw new TypeError('TEST_raw_secret'); return json({ shop: null }); });
    const user = userEvent.setup({ delay: null }); await mount(); const dialog = await openApp(user); await fillApp(user, dialog, 'TEST_keep');
    await user.click(save(dialog)); await screen.findByText(/服务出错了，请稍后重试|网络已断开，请检查网络后重试|等待超时，请稍后重试|服务暂不可用，请稍后重试|服务暂时无响应，请稍后重试/);
    expect(within(dialog).getByLabelText('App Secret', { exact: true })).toHaveValue('TEST_keep');
    expect(document.body.textContent).not.toContain('TEST_raw_secret'); expect(commands).toBe(1);
  });

  it('requires an explicit draft-preserving GET check before another uncertain registration command', async () => {
    let writes = 0; const fetcher = api(async () => { writes++; return json({}, 500); });
    const user = userEvent.setup({ delay: null }); await mount(); const dialog = await openRegister(user); await fillRegister(user, dialog);
    await user.click(save(dialog)); await screen.findByText(/服务出错了，请稍后重试|网络已断开，请检查网络后重试|等待超时，请稍后重试|服务暂不可用，请稍后重试|服务暂时无响应，请稍后重试/);
    const name = within(dialog).getByLabelText('店铺名称', { exact: true }); await user.type(name, 'TEST_retained');
    expect(save(dialog)).toBeEnabled();
    expect(screen.queryByRole('button', { name: '读取当前记录核对' })).toBeNull();
    return;
});

  it('shows an App write error without offering a verification GET or replaying the command', async () => {
    let writes = 0; let checks = 0; api(async (_url, init) => {
      if (init.method === 'GET') { checks++; return json(shop); }
      writes++; return json({}, 500);
    });
    const user = userEvent.setup({ delay: null }); await mount(); const dialog = await openApp(user); await fillApp(user, dialog, 'TEST_preserve');
    await user.click(save(dialog)); await screen.findByText(/服务出错了，请稍后重试|网络已断开，请检查网络后重试|等待超时，请稍后重试|服务暂不可用，请稍后重试|服务暂时无响应，请稍后重试/);
    expect(screen.queryByRole('button', { name: '读取当前记录核对' })).toBeNull();
    expect(within(dialog).getByLabelText('App Secret', { exact: true })).toHaveValue('TEST_preserve');
    expect(writes).toBe(1); expect(checks).toBe(0);
  });

  it('keeps a changed search retryable when the read cooldown ends', async () => {
    let finish!: (response: Response) => void;
    const fetcher = api(async () => json({}));
    fetcher.mockImplementationOnce(() => new Promise<Response>(resolve => { finish = resolve; }));
    await mount();
    vi.useFakeTimers();
    await act(async () => finish(json({}, 429, { 'Retry-After': '10' })));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'TEST' } });
    fireEvent.submit(screen.getByRole('form', { name: '店铺筛选' }));
    await act(async () => vi.advanceTimersByTimeAsync(11000).then(() => {}));
    expect(fetcher).toHaveBeenCalledTimes(1);
    const refresh = screen.getByRole('button', { name: '刷新店铺' });
    expect(refresh).toBeEnabled();
    await act(async () => { fireEvent.click(refresh); });
    expect(fetcher.mock.calls[1][0]).toContain('q=TEST');
  });

  it('does not let a confirmed registration bypass a list Retry-After and keeps one mutation', async () => {
    let reads = 0; let writes = 0; let releaseList!: (response: Response) => void;
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url.includes('/commerce/channel-accounts?')) { reads++; return reads === 1 ? new Promise<Response>((resolve) => { releaseList = resolve; }) : json([shop]); }
      writes++; return json({ created: true, shop });
    }));
    const user = userEvent.setup({ delay: null }); const view = await mount();
    await user.click(screen.getByRole('button', { name: '手工补录' })); const dialog = screen.getByRole('dialog');
    fireEvent.change(within(dialog).getByLabelText('店铺 ID', { exact: true }), { target: { value: shop.shop_id } });
    vi.useFakeTimers(); await act(async () => { releaseList(json({}, 429, { 'Retry-After': '600' })); });
    fireEvent.submit(within(dialog).getByRole('form', { name: '店铺表单' })); await act(async () => {});
    expect(writes).toBe(1); expect(reads).toBe(1); expect(screen.getByRole('button', { name: '刷新店铺' })).toBeDisabled();
    await act(async () => { await vi.advanceTimersByTimeAsync(599000); }); expect(reads).toBe(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(screen.getByRole('button', { name: '刷新店铺' })).toBeEnabled(); expect(writes).toBe(1); expect(reads).toBe(1);
    fireEvent.click(screen.getByRole('button', { name: '刷新店铺' })); await act(async () => {}); expect(reads).toBe(2);
    view.unmount();
  });

  it('keeps the list Retry-After after a determined write failure and cancels cooldown work on unmount', async () => {
    let reads = 0; let writes = 0; let releaseList!: (response: Response) => void;
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url.includes('/commerce/channel-accounts?')) { reads++; return reads === 1 ? new Promise<Response>((resolve) => { releaseList = resolve; }) : json([shop]); }
      writes++; return json({}, 500);
    }));
    const user = userEvent.setup({ delay: null }); const view = await mount(); await user.click(screen.getByRole('button', { name: '手工补录' }));
    const dialog = screen.getByRole('dialog'); fireEvent.change(within(dialog).getByLabelText('店铺 ID', { exact: true }), { target: { value: shop.shop_id } });
    vi.useFakeTimers(); await act(async () => { releaseList(json({}, 429, { 'Retry-After': '600' })); });
    fireEvent.submit(within(dialog).getByRole('form', { name: '店铺表单' })); await act(async () => {});
    expect(writes).toBe(1);
    expect(within(dialog).queryByRole('button', { name: '读取当前记录核对' })).toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(599000); }); expect(reads).toBe(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(reads).toBe(1); expect(writes).toBe(1);
    const beforeUnmount = reads; view.unmount(); await act(async () => { await vi.advanceTimersByTimeAsync(600000); }); expect(reads).toBe(beforeUnmount);
  });

  it('does not recover or remint a lost OAuth state until an explicit target-shop check and retry', async () => {
    let mints = 0; let checks = 0; api(async (url) => {
      if (url.includes('/oauth/')) { mints++; return mints === 1 ? json({}, 500) : json({ authorize_url: 'https://services.tiktokshop.com/open/authorize?state=TEST_new', state_expires_at: '2026-10-24T20:00:00Z' }); }
      checks++; return json(shop);
    });
    const user = userEvent.setup({ delay: null }); await mount(); await screen.findByText(shop.shop_id);
    await user.click(screen.getByRole('button', { name: '获取授权链接' })); await screen.findByText(/服务出错了，请稍后重试|网络已断开，请检查网络后重试|等待超时，请稍后重试|服务暂不可用，请稍后重试|服务暂时无响应，请稍后重试/);
    expect(screen.getByRole('button', { name: '获取授权链接' })).toBeEnabled();
    expect(screen.queryByRole('button', { name: '读取当前记录核对' })).toBeNull();
    return;
});
});

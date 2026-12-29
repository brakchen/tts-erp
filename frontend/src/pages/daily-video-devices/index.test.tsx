import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import DailyVideoDevices from './index';
import type { PageProps } from '../../shared/contracts';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

const props: PageProps = { bootstrap: { rootPath: '/tts', pageId: 'daily-video-devices', navigation: [], releaseId: 'TEST', roleCapabilities: { readwrite: true, admin: false } } };
const listUrl = '/tts/v2/daily-video/device-bindings';
const binding = (serial: string, index: number) => ({
  deviceSerial: serial, shopPk: 4, machineLabel: `TEST-${index}号机`, machineIndex: index,
  enabled: true, rowVersion: 1, updatedAt: '2026-12-06T10:00:00+08:00',
});
const rows = [binding('TESTDEV1', 1), binding('TESTDEV2', 2)];
const unbound = {
  deviceSerial: 'TESTFREE', shopPk: null, machineLabel: null, machineIndex: null, updatedAt: null,
  enabled: false, rowVersion: 0, publishAuthorized: false, online: true, canControl: true,
  transport: 'agent-stream-v1', adbState: 'device', connectionHost: 'TEST主机',
};
const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });

function api(command: (url: string, init: RequestInit) => Promise<Response>, shops: unknown[] = [], items: unknown[] = rows, unboundDevices?: unknown[]) {
  const fetcher = vi.fn((url: string, init: RequestInit) => {
    const method = init.method ?? 'GET';
    if (method === 'GET' && url === listUrl) {
      return Promise.resolve(json({ items, unboundDevices, serverTime: '2026-12-06T10:00:00+08:00' }));
    }
    if (method === 'GET' && url.startsWith('/tts/v2/commerce/channel-accounts')) {
      return Promise.resolve(json(shops));
    }
    return command(url, init);
  });
  vi.stubGlobal('fetch', fetcher);
  return fetcher;
}
const mount = (ui: React.ReactElement) => render(<>{ui}<Toast.Provider /></>);
async function table() { return within(await screen.findByRole('region', { name: '设备绑定表格' })); }

afterEach(() => { toastQueue.clear(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe('daily-video-devices batch soft delete', () => {
  it('selects bindings and soft-deletes them in one idempotent request', async () => {
    const calls: { url: string; init: RequestInit }[] = [];
    const fetcher = api(async (url, init) => { calls.push({ url, init }); return json({ deleted: 2, serverTime: '2026-12-06T10:00:00+08:00' }); });
    const user = userEvent.setup({ delay: null });
    mount(<DailyVideoDevices {...props} />);
    const grid = await table();
    await user.click(await grid.findByRole('checkbox', { name: '选择设备绑定 TESTDEV1' }));
    await user.click(await grid.findByRole('checkbox', { name: '选择设备绑定 TESTDEV2' }));
    expect(screen.getByText('已选 2 条')).toBeVisible();
    await user.click(screen.getByRole('button', { name: '批量删除' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText(/删除为软删除/)).toBeVisible();
    expect(within(dialog).getByText(/TESTDEV1/)).toBeVisible();
    expect(within(dialog).getByText(/TESTDEV2/)).toBeVisible();
    expect(calls).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: '确认删除' }));
    await screen.findByText('已删除 2 条设备绑定');
    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe(`${listUrl}/batch-delete`);
    expect(calls[0].init.method).toBe('POST');
    const body = JSON.parse(calls[0].init.body as string);
    expect(body.requestId).toEqual(expect.any(String));
    expect(body.items).toEqual([
      { deviceSerial: 'TESTDEV1', expectedVersion: 1 },
      { deviceSerial: 'TESTDEV2', expectedVersion: 1 },
    ]);
    await waitFor(() => expect(fetcher.mock.calls.filter(
      (call) => call[0] === listUrl && (call[1] as RequestInit).method === 'GET',
    )).toHaveLength(2));
    expect(screen.getByText('已选 0 条')).toBeVisible();
  }, 15_000);

  it('deletes a single row through the same frozen confirmation', async () => {
    const calls: { url: string; init: RequestInit }[] = [];
    api(async (url, init) => { calls.push({ url, init }); return json({ deleted: 1, serverTime: '2026-12-06T10:00:00+08:00' }); });
    const user = userEvent.setup({ delay: null });
    mount(<DailyVideoDevices {...props} />);
    const grid = await table();
    await user.click((await grid.findAllByRole('button', { name: '删除' }))[0]);
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('确认删除 1 台设备绑定？')).toBeVisible();
    await user.click(within(dialog).getByRole('button', { name: '确认删除' }));
    await screen.findByText('已删除 1 条设备绑定');
    expect(JSON.parse(calls[0].init.body as string).items).toEqual([
      { deviceSerial: 'TESTDEV1', expectedVersion: 1 },
    ]);
  });

  it.each([undefined, { readwrite: false, admin: false }])('disables delete controls without write access %#', async (roleCapabilities) => {
    api(async () => json({}));
    mount(<DailyVideoDevices bootstrap={{ ...props.bootstrap, roleCapabilities }} />);
    const grid = await table();
    expect(screen.getByRole('button', { name: '批量删除' })).toBeDisabled();
    for (const button of await grid.findAllByRole('button', { name: '删除' })) expect(button).toBeDisabled();
  });

  it('keeps the confirmation open and reports a version conflict exactly once', async () => {
    const calls: RequestInit[] = [];
    api(async (_url, init) => { calls.push(init); return json({ detail: { code: 'VERSION_CONFLICT' } }, 409); });
    const user = userEvent.setup({ delay: null });
    mount(<DailyVideoDevices {...props} />);
    const grid = await table();
    await user.click(await grid.findByRole('checkbox', { name: '选择设备绑定 TESTDEV1' }));
    await user.click(screen.getByRole('button', { name: '批量删除' }));
    const dialog = screen.getByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: '确认删除' }));
    expect(await screen.findByText('数据已变化，请刷新后确认再提交')).toBeVisible();
    expect(calls).toHaveLength(1);
    expect(screen.getByRole('dialog')).toBeVisible();
  });
});

it('shows current capability separately from online presence and denies control without permission', async () => {
  api(async () => json({}, 404));
  mount(<DailyVideoDevices {...props} />);
  const panel = await table();
  expect((await panel.findAllByText(/主机未上报/)).length).toBeGreaterThan(0);
  for (const button of await panel.findAllByRole('button', {name: '远程操控'})) expect(button).toBeDisabled();
});

describe('设备绑定页远程操控', () => {
  const devicesOnly = { ...props.bootstrap, navigation: [
    { id: 'daily-video-devices', label: '设备绑定', group: '数据工具', href: '/tts/v2/pages/daily-video-devices' },
  ] };
  const remote = { name: '远程操控' };

  it.each(['手机', '电脑'])('%s端只持有设备绑定页权限也能申请操控，首次申请不强抢', async (surface) => {
    const requests: RequestInit[] = [];
    api(async (url, init) => {
      if (url === '/tts/v2/daily-video/device-control/session') requests.push(init);
      return json({ detail: { code: 'DEVICE_CONTROL_OCCUPIED' } }, 409);
    }, [], [{ ...rows[0], canControl: true, online: true }]);
    const user = userEvent.setup({ delay: null });
    mount(<DailyVideoDevices bootstrap={devicesOnly} />);
    const area = surface === '手机'
      ? within(await screen.findByRole('article', { name: '1 号机 TEST-1号机' }))
      : await table();
    const button = await area.findByRole('button', remote);
    expect(button).toBeEnabled();
    expect(screen.queryByText(/远程操控需要「每日发布」/)).toBeNull();
    await user.click(button);
    await waitFor(() => expect(requests).toHaveLength(1));
    expect(JSON.parse(String(requests[0].body))).toMatchObject({ deviceSerial: 'TESTDEV1', force: false });
  });

  it.each(['手机', '电脑'])('%s端可直接操控未绑定手机，去绑定只预填序列号', async surface => {
    const user = userEvent.setup({ delay: null });
    const requests: RequestInit[] = [];
    api(async (url, init) => {
      if (url.endsWith('/device-control/session')) requests.push(init);
      return json({ detail: { code: 'DEVICE_CONTROL_OCCUPIED' } }, 409);
    }, [], [], [unbound]);
    mount(<DailyVideoDevices bootstrap={devicesOnly} />);
    const area = surface === '手机'
      ? within(await screen.findByRole('article', { name: '手机 TESTFREE' }))
      : await table();
    expect(await area.findByText('未绑定')).toBeVisible();
    expect(area.queryByRole('button', { name: /停用|启用|删除|编辑/ })).toBeNull();
    expect(area.queryByRole('checkbox', { name: /选择设备绑定 TESTFREE/ })).toBeNull();
    await user.click(area.getByRole('button', { name: '去绑定' }));
    const form = within(await screen.findByRole('form', { name: '设备绑定表单' }));
    const serial = form.getByRole('textbox', { name: /设备序列号/ });
    expect(serial).toHaveValue('TESTFREE');
    expect(serial).toHaveAttribute('readonly');
    await user.click(form.getByText('取消'));
    await waitFor(() => expect(screen.queryByRole('form')).toBeNull());
    await user.click(area.getByRole('button', remote));
    await waitFor(() => expect(requests).toHaveLength(1));
    expect(JSON.parse(String(requests[0].body))).toMatchObject({ deviceSerial: 'TESTFREE', force: false });
  });
  it('停用发布的助手手机可远控，全选和批量删除只针对有绑定记录的手机', async () => {
    const user = userEvent.setup({ delay: null });
    api(async () => json({}), [], [{ ...rows[0], transport: 'agent-stream-v1', enabled: false, canControl: true }],
      [unbound, { ...unbound, deviceSerial: rows[0].deviceSerial }]);
    mount(<DailyVideoDevices bootstrap={devicesOnly} />);
    const grid = await table();
    const buttons = await grid.findAllByRole('button', remote);
    expect(buttons).toHaveLength(2);
    for (const button of buttons) expect(button).toBeEnabled();
    expect(grid.getByRole('button', { name: '启用发布' })).toBeEnabled();
    await user.click(grid.getByRole('checkbox', { name: '选择全部设备绑定' }));
    await user.click(screen.getByText('批量删除'));
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByText(/TESTDEV1/)).toBeVisible();
    expect(dialog.queryByText(/TESTFREE/)).toBeNull();
  });
  it.each([
    { readwrite: false, canControl: true },
    { readwrite: true, canControl: false },
  ])('未绑定手机保留远控权限和后端可用性限制 %#', async ({ readwrite, canControl }) => {
    api(async () => json({}), [], [], [{ ...unbound, canControl }]);
    mount(<DailyVideoDevices bootstrap={{ ...devicesOnly, roleCapabilities: { readwrite, admin: false } }} />);
    const grid = await table();
    expect(await grid.findByRole('button', remote)).toBeDisabled();
    expect(within(screen.getByRole('article', { name: '手机 TESTFREE' })).getByRole('button', remote)).toBeDisabled();
  });
  it.each([
    { readwrite: false, canControl: true, canForce: false, enabled: true },
    { readwrite: true, canControl: false, canForce: false, enabled: true },
    { readwrite: true, canControl: false, canForce: true, enabled: false },
  ])('保留读写权限、后端操控能力与绑定状态限制 %#', async ({ readwrite, ...state }) => {
    api(async () => json({}), [], [{ ...rows[0], online: true, ...state }]);
    mount(<DailyVideoDevices bootstrap={{ ...devicesOnly, roleCapabilities: { readwrite, admin: false } }} />);
    const grid = await table();
    expect(await grid.findByRole('button', remote)).toBeDisabled();
    const card = await screen.findByRole('article', { name: '1 号机 TEST-1号机' });
    expect(within(card).getByRole('button', remote)).toBeDisabled();
  });
});

it('虚拟化设备绑定列表，只渲染窗口内的绑定行', async () => {
  const many = Array.from({ length: 60 }, (_, index) => binding(`TESTDEV${index}`, index + 1));
  api(async () => json({}), [], many);
  mount(<DailyVideoDevices {...props} />);
  const grid = await screen.findByRole('grid', { name: '设备绑定列表' });
  expect(grid).toHaveAttribute('aria-rowcount', '61');
  expect(within(grid).getAllByRole('row').length).toBeLessThan(60);
  expect(await within(grid).findByText('TESTDEV0')).toBeVisible();
  expect(within(grid).queryByText('TESTDEV59')).toBeNull();
});

describe('客户机管理', () => {
  const admin = { ...props.bootstrap, roleCapabilities: { readwrite: true, admin: true } };
  const host = { agentId: 'TEST01', displayName: 'TEST主机', shopPks: [4], status: 'active' };
  const phone = { deviceSerial: 'TEST001', shopPk: 4, present: true, adbState: 'device',
    bindingVersion: 2, routeGeneration: 3, routeState: 'pending' };
  async function open() {
    const user = userEvent.setup({ delay: null });
    mount(<DailyVideoDevices bootstrap={admin} />);
    await user.click(screen.getByRole('button', { name: '客户机' }));
    return user;
  }
  const shops = [{ id: 4, shop_id: 'TEST', shop_alias: 'TEST店铺', account_name: null }];
  it('首次注册由客户端完成，网页不收集密钥', async () => {
    api(async () => json({ items: [], total: 0 }), shops);
    const user = await open();
    await user.click(await screen.findByText('连接客户机'));
    expect(await screen.findByText(/读写或管理员 API Token.*连接 ERP.*查看接入的手机/)).toBeVisible();
    expect(document.querySelector('input[type=password]')).toBeNull();
  });
  it('原绑定新增和停用仍使用绑定版本', async () => {
    const writes: string[] = [];
    api(async (_, init) => { writes.push(String(init.body)); return json({}); }, shops);
    const user = userEvent.setup({ delay: null });
    mount(<DailyVideoDevices {...props} />);
    const grid = await table();
    await user.click((await grid.findAllByText('停用发布'))[0]);
    await user.click(await screen.findByText('确认停用'));
    await waitFor(() => expect(writes).toHaveLength(1));
    expect(JSON.parse(writes[0])).toMatchObject({ enabled: false, expectedVersion: 1 });
    await user.click(screen.getByText('新增绑定'));
    const form = within(await screen.findByRole('form', { name: '设备绑定表单' }));
    await user.type(form.getByRole('textbox', { name: /设备序列号/ }), 'TEST123');
    await user.click(form.getByRole('button', { name: /绑定店铺/ }));
    await user.click(await screen.findByRole('option', { name: /TEST店铺/ }));
    await user.type(form.getByRole('textbox', { name: /机号标签/ }), 'TEST');
    await user.type(form.getByRole('textbox', { name: /^机号$/ }), '3');
    await user.click(form.getByText('保存'));
    await waitFor(() => expect(writes).toHaveLength(2));
    expect(JSON.parse(writes[1])).toMatchObject({ enabled: true, expectedVersion: 0 });
  }, 15_000);
  it.each([false, true])('非管理员不加载客户机诊断，读写权限 %s', async readwrite => {
    const fetcher = api(async () => json({}, 403));
    mount(<DailyVideoDevices bootstrap={{ ...props.bootstrap, roleCapabilities: { readwrite, admin: false } }} />);
    await table();
    expect(screen.queryByText('客户机')).toBeNull();
    expect(fetcher.mock.calls.some(([url]) => url.includes('device-agents'))).toBe(false);
  });
  it('超时重试和空态', async () => {
    let count = 0;
    api(async () => {
      if (!count++) throw new DOMException('timeout', 'TimeoutError');
      return json({ items: [], total: 0 });
    });
    const user = await open();
    await screen.findByRole('alert');
    await user.click(screen.getByText('刷新客户机'));
    await screen.findByText('暂无客户机');
  });
  it('重复上报消失后允许管理员重新审批，仍冲突的设备不可审批', async () => {
    api(async url => url.endsWith('/TEST01')
      ? json({ ...host, devices: [
        { ...phone, routeState: 'conflict', canReapprove: true },
        { ...phone, deviceSerial: 'OTHER', routeState: 'conflict', canReapprove: false },
      ] })
      : json({ items: [host], total: 1 }));
    const user = await open();
    await user.click(await screen.findByText('查看详情'));
    expect(await screen.findByText('修复归属')).toBeEnabled();
    expect(screen.getByText('移机')).toBeDisabled();
    await user.click(screen.getByText('修复归属'));
    expect(screen.getByText('确认归属')).toBeVisible();
  });
  it('未绑定的手机可分配远控归属，绑定版本为 0', async () => {
    const writes: string[] = [];
    api(async (url, init) => {
      if (init.method === 'PUT') { writes.push(String(init.body)); return json({}); }
      return json(url.endsWith('/TEST01') ? { ...host, devices: [
        { ...phone, shopPk: null, bindingVersion: 0, routeGeneration: 0 },
      ] } : { items: [host], total: 1 });
    });
    const user = await open();
    await user.click(await screen.findByText('查看详情'));
    await user.click(await screen.findByText('手动分配'));
    expect(screen.getByText(/确认将设备 TEST001/)).toBeVisible();
    await user.click(screen.getByText('确认归属'));
    await waitFor(() => expect(writes).toHaveLength(1));
    expect(JSON.parse(writes[0])).toMatchObject({ expectedBindingVersion: 0, expectedGeneration: 0, reason: 'ADMIN_APPROVE' });
  });
  it('设备归属不受店铺范围限制、移机版本冲突重载、撤销须输入名称', async () => {
    let reads = 0;
    const writes: string[] = [];
    api(async (url, init) => {
      if (init.method === 'PUT') { writes.push(String(init.body)); return json({}, 409); }
      if (url.endsWith('/TEST01')) {
        reads++;
        return json({ ...host, devices: [phone, { ...phone, deviceSerial: 'OTHER', shopPk: 8, routeState: 'active' }] });
      }
      return json({ items: [host], total: 1 });
    });
    const user = await open();
    await user.click(await screen.findByText('查看详情'));
    await user.click(await screen.findByText('移机'));
    expect(screen.getByText(/OTHER/)).toBeVisible();
    await user.click(screen.getByText('确认归属'));
    await waitFor(() => expect(reads).toBe(2));
    expect(JSON.parse(writes[0]!)).toMatchObject({ expectedGeneration: 3, expectedBindingVersion: 2 });
    await user.click(await screen.findByText('撤销客户机'));
    expect(screen.getByText('确认撤销')).toBeDisabled();
    await user.type(screen.getByLabelText('输入完整主机名称确认'), host.displayName);
    expect(screen.getByText('确认撤销')).toBeEnabled();
  });
});

it('指派只提交已发布模板和指派版本，回执由详情刷新', async () => {
  const user = userEvent.setup({ delay: null });
  const host = { agentId: 'TEST01', displayName: 'TEST', devices: [], shopPks: [],
    assignmentVersion: 5, targetVersion: 8, appliedVersion: 7, reasonCode: 'CACHE_WRITE_FAILED',
    templates: [{ sourceKey: 'device.agent.v1', sourceVersion: 4 }] };
  const writes: string[] = [];
  api(async (url, init) => {
    if (init.method === 'PUT') { writes.push(String(init.body)); return json({ targetVersion: 9 }); }
    return json(url.endsWith('/TEST01') ? host : { items: [host], total: 1 });
  });
  mount(<DailyVideoDevices bootstrap={{ ...props.bootstrap, roleCapabilities: { readwrite: true, admin: true } }} />);
  await user.click(screen.getByText('客户机'));
  await user.click(await screen.findByText('查看详情'));
  await screen.findByText(/CACHE_WRITE_FAILED/);
  await user.click(screen.getByText('指派模板'));
  await user.click(screen.getByText('确认指派'));
  await waitFor(() => expect(writes).toHaveLength(1));
  expect(JSON.parse(writes[0])).toMatchObject({ expectedAssignmentVersion: 5, sourceKey: 'device.agent.v1' });
  await screen.findByText(/目标 v8 · 已应用 v7/);
});

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { Toast, toastQueue } from '@heroui/react';
import { Inventory } from './Inventory';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

vi.mock('@heroui/react', async (importOriginal) => {
  const { Table } = await import('../../test/lite-table');
  return { ...await importOriginal(), Table };
});
vi.mock('../../shared/table/VirtualizedTable', async () => {
  const { VirtualizedTable } = await import('../../test/lite-table');
  return { VirtualizedTable };
});

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

const view = { businessDate: '2026-12-15', batchId: null, startState: 'not_started', mode: 'inventory_v2',
  knownExpected: 0, unscanned: 1, updatedAt: '2026-12-15T12:00:00+08:00', shops: [] };
afterEach(() => { toastQueue.clear(); vi.unstubAllGlobals(); });

it.each([['not_started', '未启动'], ['empty', '无素材'], ['failed', '清点失败'], ['verifying', '待核对'],
  ['legacy', '未记录']])('shows server state %s', async (state, label) => {
  const data = { ...view, shops: [{ shopPk: 7, shopName: 'TEST_7', workState: state, scanState: state,
    expected: state === 'empty' ? 0 : null, confirmed: null, unsent: null, pendingVerification: null,
    progress: null, devices: { online: 0, participating: 0 }, closeout: { done: 0, total: 0, failed: 0 } }] };
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(data))));
  render(<Inventory root="/tts" auto={false} visible revision={0} />);
  expect(await screen.findByText('TEST_7')).toBeVisible();
  expect(screen.getAllByText(label).length).toBeGreaterThan(0);
});

it('ignores late previous date and retains the latest successful read on error', async () => {
  let complete!: (r: Response) => void;
  const delayed = new Promise<Response>(resolve => { complete = resolve; });
  const get = vi.fn().mockReturnValueOnce(delayed)
    .mockResolvedValueOnce(new Response(JSON.stringify({...view, businessDate: '2026-12-16', knownExpected: 19})))
    .mockResolvedValueOnce(new Response('{}', {status: 500}));
  vi.stubGlobal('fetch', get);
  const {rerender} = render(<><Inventory root="/tts" auto={false} visible revision={0} /><Toast.Provider /></>);
  fireEvent.change(screen.getByLabelText('业务日期'), {target: {value: '2026-12-16'}});
  expect(get).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', {name: '查询'}));
  expect(await screen.findByText(/已知应发 19/)).toBeVisible();
  await act(async () => complete(new Response(JSON.stringify(view))));
  rerender(<><Inventory root="/tts" auto={false} visible revision={1} /><Toast.Provider /></>);
  expect(await screen.findByText(/数据可能过期/)).toBeVisible();
  expect(screen.getByText(/已知应发 19/)).toBeVisible();
});

it('queries immediately when 今天 is clicked and re-reads on every click', async () => {
  const get = vi.fn(async (_url: string) => new Response(JSON.stringify(view)));
  vi.stubGlobal('fetch', get);
  render(<Inventory root="/tts" auto={false} visible revision={0} />);
  expect(await screen.findByText(/已知应发 0/)).toBeVisible();
  expect(get).toHaveBeenCalledTimes(1);
  await act(async () => fireEvent.click(screen.getByRole('button', {name: '今天'})));
  expect(get).toHaveBeenCalledTimes(2);
  expect(get.mock.calls.at(-1)?.[0]).toBe('/tts/v2/daily-video/days');
  expect(screen.getByLabelText('业务日期')).toHaveValue('');
  await act(async () => fireEvent.click(screen.getByRole('button', {name: '今天'})));
  expect(get).toHaveBeenCalledTimes(3);
  expect(get.mock.calls.at(-1)?.[0]).toBe('/tts/v2/daily-video/days');
});

it('controls an idle device by serial only with write access', async () => {
  const shop = {shopPk: 7, shopName: 'TEST_7', devices: {}, closeout: {}, deviceRuns: [],
    currentDevices: [{deviceSerial: 'TEST_IDLE', canControl: true}]};
  vi.stubGlobal('fetch', vi.fn(async url => new Response(JSON.stringify(String(url).includes('/items')
    ? {items: [], nextCursor: null, asOf: view.updatedAt} : String(url).includes('/shops/') ? shop
    : {...view, batchId: 'TEST', shops: [shop]}))));
  const control = vi.fn();
  const props = {root: '/tts', auto: false, visible: true, revision: 0};
  const {rerender} = render(<Inventory {...props} control={control} />);
  fireEvent.click(await screen.findByText('查看清单'));
  fireEvent.click(await screen.findByText('远控 TEST_IDLE'));
  expect(control).toHaveBeenCalledWith('TEST_IDLE');
  rerender(<Inventory {...props} />);
  expect(screen.queryByText('远控 TEST_IDLE')).toBeNull();
});

it('shows phone evidence without a video ID', async () => {
  const shop = {shopPk: 7, shopName: 'TEST_7', devices: {}, closeout: {}, deviceRuns: []};
  const items = [{publicationKey: 'k', bucket: 'confirmed',
    verifiedAt: view.updatedAt, evidenceRefs: ['urn:tts-daily:evidence:sha256:TEST']},
    {publicationKey: 'k2', bucket: 'pendingVerification', issueCode: 'INVALID_PUBLICATION_EVIDENCE'}];
  vi.stubGlobal('fetch', vi.fn(async url => new Response(JSON.stringify(String(url).includes('/items')
    ? {items, nextCursor: null, asOf: view.updatedAt} : String(url).includes('/shops/') ? shop
    : {...view, batchId: 'TEST', shops: [shop]}))));
  render(<Inventory root="/tts" auto={false} visible revision={0} />);
  fireEvent.click(await screen.findByText('查看清单'));
  fireEvent.click(await screen.findByText('核验凭据'));
  expect(screen.getByText('urn:tts-daily:evidence:sha256:TEST')).toBeVisible();
  expect(screen.getByText(/凭据与原运行不符/)).toBeVisible();
  expect(screen.getByText(/请勿重发/)).toBeVisible();
});

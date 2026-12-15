import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { Inventory } from './Inventory';

const view = { businessDate: '2026-12-15', batchId: null, startState: 'not_started', mode: 'inventory_v2',
  knownExpected: 0, unscanned: 1, updatedAt: '2026-12-15T12:00:00+08:00', shops: [] };
afterEach(() => vi.unstubAllGlobals());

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
  const {rerender} = render(<Inventory root="/tts" auto={false} visible revision={0} />);
  fireEvent.change(screen.getByLabelText('业务日期'), {target: {value: '2026-12-16'}});
  expect(await screen.findByText(/已知应发 19/)).toBeVisible();
  await act(async () => complete(new Response(JSON.stringify(view))));
  rerender(<Inventory root="/tts" auto={false} visible revision={1} />);
  expect(await screen.findByText(/数据可能过期/)).toBeVisible();
  expect(screen.getByText(/已知应发 19/)).toBeVisible();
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

it('preserves exact platform ID and shows only the evidence reference', async () => {
  const shop = {shopPk: 7, shopName: 'TEST_7', devices: {}, closeout: {}, deviceRuns: []};
  const items = [{publicationKey: 'k', bucket: 'confirmed', platformVideoId: '7123456789012345678',
    verifiedAt: view.updatedAt, evidenceRefs: ['urn:tts-daily:evidence:sha256:TEST']},
    {publicationKey: 'k2', bucket: 'pendingVerification', issueCode: 'PLATFORM_ID_CONFLICT'}];
  vi.stubGlobal('fetch', vi.fn(async url => new Response(JSON.stringify(String(url).includes('/items')
    ? {items, nextCursor: null, asOf: view.updatedAt} : String(url).includes('/shops/') ? shop
    : {...view, batchId: 'TEST', shops: [shop]}))));
  render(<Inventory root="/tts" auto={false} visible revision={0} />);
  fireEvent.click(await screen.findByText('查看清单'));
  expect(await screen.findByText('7123456789012345678')).toBeVisible();
  fireEvent.click(screen.getByText('核验凭据'));
  expect(screen.getByText('urn:tts-daily:evidence:sha256:TEST')).toBeVisible();
  expect(screen.getByText(/作品 ID 已归属其他视频/)).toBeVisible();
  expect(screen.getByText(/请勿重发/)).toBeVisible();
});

it('only requests a Shop candidate on explicit click and keeps verification pending', async () => {
  const shop = {shopPk: 7, shopName: 'TEST_7', devices: {}, closeout: {}, deviceRuns: [], shopAnalytics: 'granted'};
  const items = [{publicationKey: 'k', bucket: 'pendingVerification'}];
  const requests = vi.fn(async url => new Response(JSON.stringify(String(url).endsWith('/shop-video')
    ? {state: 'candidate', candidateId: '7123456789012345678'}
    : String(url).includes('/items') ? {items, nextCursor: null, asOf: view.updatedAt}
    : String(url).includes('/shops/') ? shop : {...view, batchId: 'TEST', shops: [shop]})));
  vi.stubGlobal('fetch', requests);
  render(<Inventory root="/tts" auto={false} visible revision={0} control={vi.fn()} />);
  fireEvent.click(await screen.findByText('查看清单'));
  const button = await screen.findByText('查店铺作品 ID');
  expect(requests.mock.calls.some(([url]) => String(url).endsWith('/shop-video'))).toBe(false);
  fireEvent.click(button);
  expect(await screen.findByText(/候选作品 ID 7123456789012345678 · 仍待核验/)).toBeVisible();
  expect(screen.getByText(/请勿重发/)).toBeVisible();
});

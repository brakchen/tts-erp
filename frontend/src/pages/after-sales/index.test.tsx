import { Toast, toastQueue } from '@heroui/react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Cases } from './index';
import type { PageProps } from '../../shared/contracts';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes({ viewportWidth: 1800 });

const props: PageProps = { bootstrap: { rootPath: '/tts', pageId: 'after-sales', navigation: [], releaseId: 'TEST' } };
const lines = [
  { externalCaseLineId: 'TEST_LINE_1', quantity: '1.0000', refundAmount: '528687.0000', currency: 'VND', productName: 'TEST_<script> polo', variantName: '黑色 3XL', shouldReplenishStock: false, spuId: 'TEST_SPU_1', imageUrl: '/tts/static/TEST_after_sales.webp' },
];
const items = [
  { casePk: 1, externalCaseId: 'TEST_CASE_4043062', shopPk: 1, orderPk: 10, orderId: 'TEST_ORDER_5775553', caseType: 'RETURN_AND_REFUND', status: 'AWAITING_BUYER_SHIP', reasonCode: 'ecom_reason_change_mind', reasonText: 'Change of mind', reasonLabelZh: '改变主意', refundAmount: '528687.0000', currency: 'VND', createdAtSource: '2026-11-13T02:34:49+00:00', updatedAtSource: '2026-11-13T02:34:49+00:00', handledAt: null, handledBy: null, lines },
  { casePk: 2, externalCaseId: 'TEST_CASE_4042134', shopPk: 1, orderPk: 11, orderId: 'TEST_ORDER_5778001', caseType: 'CANCEL', status: 'CANCELLATION_REQUEST_COMPLETE', reasonCode: 'returned_to_shipper_other', reasonText: 'Package delivery failed', reasonLabelZh: null, refundAmount: null, currency: null, createdAtSource: '2026-11-12T08:00:00+00:00', updatedAtSource: '2026-11-12T08:00:00+00:00', handledAt: '2026-11-13T03:34:49+00:00', handledBy: 'api_key:TEST_abcd', lines: [] },
];
const page = { items, total: 2, limit: 50, offset: 0 };
const statuses = { statusesByCaseType: { CANCEL: ['CANCELLATION_REQUEST_COMPLETE'], RETURN_AND_REFUND: ['AWAITING_BUYER_SHIP', 'RETURN_OR_REFUND_REQUEST_COMPLETE'] } };
const json = (data: unknown, status = 200, headers = {}) => new Response(JSON.stringify(data), { status, headers });
const mockFetch = () => vi.fn().mockImplementation((url: string) => Promise.resolve(json(
  String(url).includes('/shops') ? { shops: {}, readyShopPks: [] } : String(url).includes('/handled') ? { casePk: 1, handled: true, handledAt: '2026-11-13T03:34:49+00:00', handledBy: 'api_key:TEST_abcd' }
    : String(url).includes('/statuses') ? statuses : page)));
async function mount() { return render(<><Cases extra="" {...props} /><Toast.Provider /></>); }
// 虚拟化表格按 1fr 均分列宽：首列与不换行内容需要最小宽度，否则会压到相邻单元格。
function columnWidth(table: HTMLElement, name: string) {
  const header = within(table).getByRole('columnheader', { name });
  const wrapper = header.closest('[role="presentation"]') as HTMLElement | null;
  return Number.parseFloat(wrapper?.style.width ?? '0');
}
afterEach(() => { toastQueue.clear(); vi.unstubAllGlobals(); vi.useRealTimers(); });

describe('after-sales page', () => {
  it('renders case list with type/status/reason labels and escapes line content', async () => {
    const fetcher = mockFetch(); vi.stubGlobal('fetch', fetcher);
    await mount();
    const table = await screen.findByRole('grid', { name: '售后案例' });
    expect(await within(table).findByText('黑色 3XL ×1')).toBeVisible();
    expect(within(table).queryByText(/TEST_<script> polo /)).toBeNull();
    expect(within(table).getByText('SPU TEST_SPU_1')).toBeVisible();
    const thumbnail = within(table).getByRole('img', { name: 'TEST_<script> polo 主图' });
    expect(thumbnail).toHaveAttribute('src', '/tts/static/TEST_after_sales.webp');
    expect(thumbnail).toHaveAttribute('loading', 'lazy');
    expect(thumbnail).toHaveAttribute('width', '48');
    expect(thumbnail).toHaveAttribute('height', '48');
    expect(document.querySelector('script')).toBeNull();
    expect(within(table).getByText('退货退款')).toBeVisible();
    expect(within(table).getByText('订单取消')).toBeVisible();
    expect(within(table).getByText('等待买家寄回')).toBeVisible();
    expect(within(table).getByText('取消完成')).toBeVisible();
    // 已配置中文转译的码：主行中文标签 + 次行英文 reason code，不再展示英文原文
    expect(within(table).getByText('改变主意')).toBeVisible();
    expect(within(table).getByText('ecom_reason_change_mind')).toBeVisible();
    expect(within(table).queryByText('Change of mind')).toBeNull();
    // 未收录的码回退展示英文原文
    expect(within(table).getByText('Package delivery failed')).toBeVisible();
    expect(within(table).getByText('528,687 VND')).toBeVisible();
    expect(within(table).getByRole('button', { name: '标记已处理' })).toBeVisible();
    expect(within(table).getByText(/已处理 · api_key:TEST_abcd/)).toBeVisible();
    expect(screen.getByText('售后案例（共 2 条）')).toBeVisible();
    expect(fetcher.mock.calls.filter((call: unknown[]) => String(call[0]).includes('/cases')).length).toBe(1);
  });
  it('marks a case handled via POST and updates the row in place', async () => {
    const fetcher = mockFetch(); vi.stubGlobal('fetch', fetcher);
    const user = userEvent.setup({ delay: null }); await mount();
    const table = await screen.findByRole('grid', { name: '售后案例' });
    await user.click(await within(table).findByRole('button', { name: '标记已处理' }));
    const post = fetcher.mock.calls.find((call: unknown[]) => String(call[0]).includes('/handled'));
    expect(post).toBeDefined();
    expect((post![1] as RequestInit).method).toBe('POST');
    expect(JSON.parse((post![1] as RequestInit).body as string)).toEqual({ handled: true });
    const cells = await within(table).findAllByText(/已处理 · api_key:TEST_abcd/);
    expect(cells.length).toBe(2);
  });
  it('surfaces mark failures without touching the row', async () => {
    vi.stubGlobal('fetch', vi.fn().mockImplementation((url: string) => Promise.resolve(
      String(url).includes('/shops') ? { shops: {}, readyShopPks: [] } : String(url).includes('/handled') ? json({ detail: 'denied' }, 403)
        : json(String(url).includes('/statuses') ? statuses : page))));
    const user = userEvent.setup({ delay: null }); await mount();
    const table = await screen.findByRole('grid', { name: '售后案例' });
    await user.click(await within(table).findByRole('button', { name: '标记已处理' }));
    expect(await screen.findByText(/标记已处理失败（HTTP 403）/)).toBeVisible();
    expect(await within(table).findByRole('button', { name: '标记已处理' })).toBeVisible();
  });
  it('rejects malformed payloads rather than rendering partial state', async () => {
    vi.stubGlobal('fetch', vi.fn().mockImplementation((url: string) => Promise.resolve(json(url.includes('/statuses') ? statuses : { items: [{ ...items[0], refundAmount: 'lots' }], total: 1, limit: 50, offset: 0 }))));
    await mount();
    expect(await screen.findByText('售后案例响应格式错误')).toBeVisible();
    expect(screen.queryByRole('grid', { name: '售后案例' })).toBeNull();
  });
  it('distinguishes an empty result from an error', async () => {
    vi.stubGlobal('fetch', vi.fn().mockImplementation((url: string) => Promise.resolve(json(url.includes('/statuses') ? statuses : { items: [], total: 0, limit: 50, offset: 0 }))));
    await mount();
    expect(await screen.findByText('暂无售后案例')).toBeVisible();
    expect(screen.getByText('售后案例（共 0 条）')).toBeVisible();
  });
  it('offers the 全部/只看取消/只看退货 type filter options', async () => {
    const fetcher = mockFetch(); vi.stubGlobal('fetch', fetcher);
    await mount();
    await screen.findByRole('grid', { name: '售后案例' });
    const typeSelect = screen.getByLabelText('类型');
    expect([...typeSelect.querySelectorAll('option')].map((option) => [option.getAttribute('value'), option.textContent]))
      .toEqual([['', '全部'], ['REFUND_ONLY','仅退款'], ['CANCEL', '只看取消'], ['RETURN_AND_REFUND', '只看退货']]);
  });
  it('builds filter query params and resets offset on filter change', async () => {
    const fetcher = mockFetch(); vi.stubGlobal('fetch', fetcher);
    const user = userEvent.setup({ delay: null }); await mount();
    await screen.findByRole('grid', { name: '售后案例' });
    await user.selectOptions(screen.getByLabelText('类型'), 'RETURN_AND_REFUND');
    await user.selectOptions(screen.getByLabelText('处理'), 'false');
    await user.type(screen.getByLabelText('订单号'), 'TEST_ORDER');
    await user.click(screen.getByRole('button', { name: '应用筛选' }));
    const caseCalls = fetcher.mock.calls.filter((call: unknown[]) => String(call[0]).includes('/cases')).map((call: unknown[]) => String(call[0]));
    const last = caseCalls[caseCalls.length - 1];
    expect(last).toContain('caseType=RETURN_AND_REFUND');
    expect(last).toContain('handled=false');
    expect(last).toContain('orderIdSearch=TEST_ORDER');
    expect(last).toContain('offset=0');
  });
  it('virtualizes the case table and unmounts rows outside the viewport', async () => {
    const manyItems = Array.from({ length: 50 }, (_, index) => ({
      ...items[0],
      casePk: 100 + index,
      externalCaseId: `TEST_CASE_VIRTUAL_${index}`,
    }));
    vi.stubGlobal('fetch', vi.fn().mockImplementation((url: string) => Promise.resolve(json(
      String(url).includes('/statuses') ? statuses : { items: manyItems, total: 50, limit: 50, offset: 0 }))));
    await mount();
    const table = await screen.findByRole('grid', { name: '售后案例' });
    expect(await within(table).findByText('TEST_CASE_VIRTUAL_0')).toBeVisible();
    expect(table).toHaveAttribute('aria-rowcount', '51');
    const renderedRows = within(table).getAllByRole('row');
    expect(renderedRows.length).toBeGreaterThan(1);
    expect(renderedRows.length).toBeLessThan(50);
    expect(within(table).queryByText(/TEST_CASE_VIRTUAL_49/)).toBeNull();
  });
  it('给商品明细列与处理状态列留出最小宽度', async () => {
    const fetcher = mockFetch(); vi.stubGlobal('fetch', fetcher);
    await mount();
    const table = await screen.findByRole('grid', { name: '售后案例' });
    await within(table).findByText('黑色 3XL ×1');
    expect(columnWidth(table, '售后编号')).toBeGreaterThanOrEqual(196);
    expect(columnWidth(table, '售后原因')).toBeGreaterThanOrEqual(240);
    expect(columnWidth(table, '商品明细')).toBeGreaterThanOrEqual(264);
    expect(columnWidth(table, '创建时间')).toBeGreaterThanOrEqual(180);
    expect(columnWidth(table, '处理状态')).toBeGreaterThanOrEqual(136);
  });
});

describe("analysis workspace",()=>{
 afterEach(()=>history.replaceState(null,"","/"))
 it("preserves case filters across SPU changes and clears both sets on reset", async () => {
  const {default: Page} = await import("./Workspace")
  history.replaceState(null, "", "/?afterTab=2")
  const fetcher = mockFetch()
  vi.stubGlobal("fetch", fetcher)
  render(<><Page {...props}/><Toast.Provider/></>)
  const user = userEvent.setup({ delay: null })
  await user.selectOptions(screen.getByLabelText("处理"), "false")
  fireEvent.change(screen.getByLabelText("订单号"), {target:{value:"TEST_ORDER"}})
  await user.type(screen.getByLabelText("订单号"), "{Enter}")
  fireEvent.change(screen.getByLabelText("SPU"), {target:{value:"ABC"}})
  const last = fetcher.mock.calls.map(([url]) => String(url)).filter(url => url.includes("/cases?")).pop()
  expect(last).toContain("handled=false")
  expect(last).toContain("orderIdSearch=TEST_ORDER")
  expect(last).toContain("spuIdSearch=ABC")
  expect(screen.getAllByRole("button", {name:"刷新"})).toHaveLength(1)
  await user.click(screen.getByRole("button", {name:"重置"}))
  expect(screen.getByLabelText("SPU")).toHaveValue("")
  expect(screen.getByLabelText("处理")).toHaveValue("")
  fireEvent.change(screen.getByLabelText("订单号"), {target:{value:"TEST_ORDER"}})
  await user.click(screen.getByRole("button", {name:"重置"}))
  expect(screen.getByLabelText("订单号")).toHaveValue("")
 })
 it("opens four tabs and keeps filters when moving between views",async()=>{
  const {default:Page}=await import('./Workspace')
  const watermark={stale:true,completeThrough:null,revision:"TEST_1",
    coverage:{mode:"UNAVAILABLE",authorizedCount:1,includedCount:0,includedShopPks:[],
      shops:[{shopPk:1,state:"MISSING",missingSources:["logistics"],staleSources:[],failedSources:[],
        sourceTimes:{orders:null,after_sales:null,logistics:null},
        logistics:{updating:false,lastOutcome:null,failedOrders:null,unprocessedOrders:null}}]}}
  vi.stubGlobal("fetch",vi.fn(async(url:string)=>url.includes("/shops")?json({shops:{1:"TEST_shop",2:"TEST_ready"},readyShopPks:[2]}):url.includes("/overview")?json({watermark,summary:{cases:4,withdrawn:0,validOrders:1,monitoredOrders:1},matrix:[]}):url.includes("/cohorts")?json({detail:"MISSING_SOURCE_WATERMARK"},503):url.includes("/statuses")?json(statuses):url.includes("/cases")?json(page):json({watermark,items:[],total:0})))
  render(<><Page {...props}/><Toast.Provider/></>)
  expect(await screen.findByText(/同步滞后/)).toBeVisible()
  expect(await screen.findByText("暂无匹配记录")).toBeVisible()
  const user=userEvent.setup({ delay: null })
  await user.click(screen.getByRole("button",{name:/shopPk/}));await user.click(await screen.findByRole("option",{name:"TEST_shop"}))
  await user.click(screen.getByRole("button",{name:"签收批次"}))
  expect((await screen.findByText('售后数据不可用')).closest('[data-slot="toast"]')).toHaveTextContent("同步水位不足")
  expect(await screen.findByText(/缺少物流完整记录/)).toBeVisible()
  await user.click(screen.getByRole("button",{name:"TEST_ready"}))
  expect(location.search).toContain("shopPk=2")
  await user.click(screen.getByRole("button",{name:"售后明细"}))
  expect(await screen.findByText("改变主意")).toBeVisible()
  await user.click(screen.getByRole("button",{name:"监控规则"}))
  expect(await screen.findByText(/不改变已发布配置/)).toBeVisible()
  expect(location.search).toContain("shopPk=2")
 })
 it("virtualizes the checklist table and unmounts off-screen groups", async () => {
  const {default:Page} = await import('./Workspace')
  const watermark = {stale:false,completeThrough:null,revision:'TEST_1'}
  const groups = Array.from({length:50},(_,index)=>({
    groupKey:`TEST_GROUP_${index}`, shopPk:1, spuPk:index+1, spuId:`TEST_SPU_${index}`,
    reason:'size', cases:1, orders:1, orders7:1, orders30:1, days:1, days30:1,
    peak2in7:1, shopOrders7:1, shopOrders30:1, latestAt:'2026-12-01', rules:[],
    state:null, eventId:null, daily:[{day:'2026-12-01', orders:1}],
  }))
  vi.stubGlobal('fetch', vi.fn(async (url:string) => json(
    String(url).includes('/shops') ? {shops:{'1':'TEST_shop'},readyShopPks:[1]}
      : String(url).includes('/overview') ? {watermark,summary:{cases:0,withdrawn:0,validOrders:0,monitoredOrders:0},matrix:[]}
      : {watermark,items:groups,total:50,limit:50,offset:0}
  )))
  render(<><Page {...props}/><Toast.Provider/></>)
  const table = await screen.findByRole('grid', {name:'核查清单'})
  expect(await within(table).findByText('TEST_shop TEST_SPU_0')).toBeVisible()
  expect(table).toHaveAttribute('aria-rowcount', '51')
  const renderedRows = within(table).getAllByRole('row')
  expect(renderedRows.length).toBeGreaterThan(1)
  expect(renderedRows.length).toBeLessThan(50)
  expect(within(table).queryByText(/TEST_SPU_49/)).toBeNull()
 })
 it("virtualizes the cohort table and unmounts off-screen batches", async () => {
  const {default:Page} = await import('./Workspace')
  history.replaceState(null, "", "/?afterTab=1")
  const watermark = {stale:false, completeThrough:'2026-12-01', revision:'TEST_1', generatedAt:'2026-12-18T00:00:00+07:00'}
  const counts = {orders:10, units:12, wrong:1, fit:0, size:1, description:0, either:1}
  const comparison = (signal: string) => ({
    rate:0.1, baselineRate:0.05, deltaPp:5, multiple:2, signal,
    shares:{problem:0.1, units:0.05, orders:0.05, problemMinusUnitsPp:5, problemMinusOrdersPp:5},
  })
  const row = (index: number) => ({
    scope:'spu', shopPk:1, spuPk:index+1, spuId:`TEST_SPU_${index}`,
    current:counts, baseline:counts,
    metrics:{size:comparison('REVIEW'), description:comparison('NORMAL'), either:comparison('NORMAL')},
  })
  const items = Array.from({length:50}, (_, index) => row(index))
  vi.stubGlobal('fetch', vi.fn(async (url:string) => json(
    String(url).includes('/shops') ? {shops:{'1':'TEST_shop'}, readyShopPks:[1]}
      : {watermark,
         window:{signedFrom:'2026-12-01', signedTo:'2026-12-07', baselineFrom:'2026-11-03', baselineTo:'2026-11-30', observedThrough:'2026-12-18', observationHours:336, timezone:'Asia/Ho_Chi_Minh'},
         summary:row(0), shops:[], items, total:50, limit:50, offset:0, warnings:[]}
  )))
  render(<><Page {...props}/><Toast.Provider/></>)
  const table = await screen.findByRole('grid', {name:'签收批次'})
  expect(await within(table).findByText('TEST_shop TEST_SPU_0')).toBeVisible()
  expect(table).toHaveAttribute('aria-rowcount', '51')
  const renderedRows = within(table).getAllByRole('row')
  expect(renderedRows.length).toBeGreaterThan(1)
  expect(renderedRows.length).toBeLessThan(50)
  expect(within(table).queryByText(/TEST_SPU_49/)).toBeNull()
 })
 it("keeps date filters in a draft and re-reads both views on every query",async()=>{
  const {default:Page}=await import('./Workspace')
  const watermark={stale:false,completeThrough:null,revision:'TEST_1'}
  const fetcher=vi.fn(async(url:string)=>json(
    url.includes('/shops')?{shops:{},readyShopPks:[]}:url.includes('/overview')?{watermark,summary:{cases:0,withdrawn:0,validOrders:0,monitoredOrders:0},matrix:[]}:{watermark,items:[],total:0}
  ))
  vi.stubGlobal('fetch',fetcher)
  render(<><Page {...props}/><Toast.Provider/></>)
  await screen.findByText('暂无匹配记录')
  const reads=(path:string)=>fetcher.mock.calls.filter(([url])=>String(url).includes(path))
  const before=reads('/overview').length
  const count=fetcher.mock.calls.length
  fireEvent.change(screen.getByLabelText('从'),{target:{value:'2026-12-01'}})
  expect(fetcher).toHaveBeenCalledTimes(count)
  await userEvent.click(screen.getByRole('button',{name:'查询'}))
  await waitFor(()=>expect(reads('/overview')).toHaveLength(before+1))
  expect(reads('/groups')).toHaveLength(before+1)
  expect(reads('/overview').at(-1)?.[0]).toContain('from=2026-12-01')
  await userEvent.click(screen.getByRole('button',{name:'查询'}))
  await waitFor(()=>expect(reads('/overview')).toHaveLength(before+2))
  expect(reads('/groups')).toHaveLength(before+2)
 })
 it("shows slow reads only in a toast and dismisses it on failure", async () => {
  const {default:Page}=await import("./Workspace")
  let finish!: () => void
  const gate = new Promise<void>(resolve => { finish = resolve })
  vi.stubGlobal("fetch",vi.fn(async()=>{ await gate; return json({},500) }))
  render(<><Page {...props}/><Toast.Provider/></>)
  expect((await screen.findByText("正在加载售后数据…")).closest('[data-slot="toast"]')).not.toBeNull()
  expect(screen.queryByText("加载中…")).toBeNull()
  finish()
  await screen.findByRole("alert")
  await waitFor(() => expect(screen.queryByText("正在加载售后数据…")).toBeNull())
 })
 it.each([[403,"无访问权限"],[409,"数据已更新"],[500,"加载失败"]] as const)("handles %s with no fallback",async(code,label)=>{
  const {default:Page}=await import("./Workspace")
  vi.stubGlobal("fetch",vi.fn(async()=>json({},code)))
  render(<><Page {...props}/><Toast.Provider/></>)
  expect(screen.queryByText("加载中…")).toBeNull()
  expect(await screen.findByRole("alert")).toHaveTextContent(label)
 })
 it("给签收批次首列留出最小宽度", async () => {
  const {default:Page} = await import('./Workspace')
  history.replaceState(null, "", "/?afterTab=1")
  const watermark = {stale:false, completeThrough:'2026-12-01', revision:'TEST_1', generatedAt:'2026-12-18T00:00:00+07:00'}
  const counts = {orders:10, units:12, wrong:1, fit:0, size:1, description:0, either:1}
  const comparison = (signal: string) => ({
    rate:0.1, baselineRate:0.05, deltaPp:5, multiple:2, signal,
    shares:{problem:0.1, units:0.05, orders:0.05, problemMinusUnitsPp:5, problemMinusOrdersPp:5},
  })
  const row = (index: number) => ({
    scope:'spu', shopPk:1, spuPk:index+1, spuId:`TEST_SPU_${index}`,
    current:counts, baseline:counts,
    metrics:{size:comparison('REVIEW'), description:comparison('NORMAL'), either:comparison('NORMAL')},
  })
  vi.stubGlobal('fetch', vi.fn(async (url:string) => json(
    String(url).includes('/shops') ? {shops:{'1':'TEST_shop'}, readyShopPks:[1]}
      : {watermark,
         window:{signedFrom:'2026-12-01', signedTo:'2026-12-07', baselineFrom:'2026-11-03', baselineTo:'2026-11-30', observedThrough:'2026-12-18', observationHours:336, timezone:'Asia/Ho_Chi_Minh'},
         summary:row(0), shops:[], items:[row(0)], total:1, limit:50, offset:0, warnings:[]}
  )))
  render(<><Page {...props}/><Toast.Provider/></>)
  const table = await screen.findByRole('grid', {name:'签收批次'})
  await within(table).findByText('TEST_shop TEST_SPU_0')
  expect(columnWidth(table, '店铺 / SPU')).toBeGreaterThanOrEqual(192)
 })
 it("给店铺原因矩阵与核查清单首列留出最小宽度", async () => {
  const {default:Page} = await import('./Workspace')
  const watermark = {stale:false,completeThrough:null,revision:'TEST_1'}
  const groups = [{
    groupKey:'TEST_GROUP_0', shopPk:1, spuPk:1, spuId:'TEST_SPU_0',
    reason:'size', cases:1, orders:1, orders7:1, orders30:1, days:1, days30:1,
    peak2in7:1, shopOrders7:1, shopOrders30:1, latestAt:'2026-12-01', rules:[],
    state:null, eventId:null, daily:[{day:'2026-12-01', orders:1}],
  }]
  vi.stubGlobal('fetch', vi.fn(async (url:string) => json(
    String(url).includes('/shops') ? {shops:{'1':'TEST_shop'},readyShopPks:[1]}
      : String(url).includes('/overview') ? {watermark,summary:{cases:0,withdrawn:0,validOrders:0,monitoredOrders:0},matrix:[{shopPk:1,uniqueOrders:3,byReason:{size:0,wrong:1,fit:0,description:0,wrong_product:0,variation:0,pickup_timeout:0}}]}
      : {watermark,items:groups,total:1,limit:50,offset:0}
  )))
  render(<><Page {...props}/><Toast.Provider/></>)
  const matrix = await screen.findByRole('grid', {name:'店铺原因矩阵'})
  const checklist = await screen.findByRole('grid', {name:'核查清单'})
  await within(checklist).findByText('TEST_shop TEST_SPU_0')
  expect(columnWidth(matrix, '店铺')).toBeGreaterThanOrEqual(160)
  expect(columnWidth(checklist, '店铺 / SPU')).toBeGreaterThanOrEqual(192)
 })
})

it("respects retry-after on a throttled dashboard",async()=>{
  const {default:Page}=await import("./Workspace")
  const fetch=vi.fn(async()=>json({},429,{"Retry-After":"30"}))
  vi.stubGlobal("fetch",fetch)
  render(<><Page {...props}/><Toast.Provider/></>)
  await screen.findByRole("alert")
  const refresh=screen.getByRole("button",{name:"刷新"})
  expect(refresh).toBeDisabled()
  const n=fetch.mock.calls.length
  await userEvent.click(refresh)
  expect(fetch).toHaveBeenCalledTimes(n)
})

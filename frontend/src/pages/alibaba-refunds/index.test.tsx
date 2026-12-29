import { render, screen, waitFor, fireEvent, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { Toast, toastQueue } from '@heroui/react';
import Page from './index';
import { decodeDetail, decodeList } from './decode';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes({ viewportWidth: 1600 });

const now='2026-12-15T12:00:00+08:00';
const row={accountId:'TEST_A',refundId:'900719925474099312',orderId:'TEST_P',productTitle:'<script>TEST</script>',sellerName:null,itemCount:1,kindCount:1,sameOrderCount:2,titleType:null,capturedAt:now,pickup:null};
const data={asOf:now,records:[row],accounts:['TEST_A','TEST_B'],statusOptions:[],summary:{today:1,older:1,unknown:0,all:2,lastCapturedAt:now,lastCreatedAt:null},offset:0,limit:20,total:1,orderTotal:1};
const json=(value:unknown)=>new Response(JSON.stringify({code:0,data:value}));
const mount=()=>render(<><Page bootstrap={{rootPath:'/tts',pageId:'alibaba-refunds',navigation:[],releaseId:'TEST'}}/><Toast.Provider/></>);
afterEach(()=>{toastQueue.clear();vi.unstubAllGlobals();});

it('keeps identifiers, resets filters and reads secondary resources only when opened',async()=>{
  const user=userEvent.setup({ delay: null });
  const fetcher=vi.fn(async(url:string)=>url.includes('/logs')?json({asOf:now,events:[]}):json(data));
  vi.stubGlobal('fetch',fetcher);
  mount();
  expect(await screen.findByText(row.productTitle)).toBeVisible();
  expect(document.querySelector('script')).toBeNull();
  expect(screen.queryByText('采购助手退货标记')).toBeNull();
  expect(fetcher.mock.calls.map(([url])=>url)).toEqual(['/tts/v2/alibaba/refunds?scope=today&offset=0']);
  await user.click(screen.getByLabelText('复制退款单号 '+row.refundId));
  expect(await navigator.clipboard.readText()).toBe(row.refundId);
  await user.click(screen.getByText('历史 1'));
  await user.click(await screen.findByText('全部 2'));
  await user.click(screen.getByLabelText('一单多退'));
  const input=screen.getByLabelText('搜索退款');
  await user.type(input,'商品{Enter}');
  await waitFor(()=>expect(fetcher).toHaveBeenCalledTimes(5));
  expect(decodeURIComponent(fetcher.mock.calls[4][0])).toContain('multipleOnly=true&q=商品');
  await user.clear(input);
  await waitFor(()=>expect(fetcher).toHaveBeenCalledTimes(6));
  await user.selectOptions(screen.getByLabelText('采购账号'),'TEST_B');
  expect(fetcher.mock.calls[6][0]).toContain('accountId=TEST_B&scope=today&offset=0');
  await user.click(screen.getByText('采集日志'));
  expect(await screen.findByText('暂无日志')).toBeVisible();
  expect(fetcher.mock.calls[7][0]).toContain('/logs?accountId=TEST_B');
  const account=screen.getByLabelText('日志账号');
  await user.clear(account);
  await user.type(account,'TEST_NO_ROWS');
  await user.click(screen.getByText('查询日志'));
  await waitFor(()=>expect(fetcher.mock.calls[8][0]).toContain('/logs?accountId=TEST_NO_ROWS'));
  await screen.findByText('暂无日志');
  await user.click(screen.getByText('查询日志'));
  await waitFor(()=>expect(fetcher.mock.calls[9][0]).toBe(fetcher.mock.calls[8][0]));
}, 15_000);

it('applies pickup dates only on query and re-reads an unchanged date',async()=>{
  const user=userEvent.setup({ delay: null });
  const fetcher=vi.fn(async(_url:string)=>json(data));
  vi.stubGlobal('fetch',fetcher);
  mount();
  await screen.findByText(row.productTitle);
  const count=fetcher.mock.calls.length;
  fireEvent.change(screen.getByLabelText('取件日'),{target:{value:'2026-12-14'}});
  expect(fetcher).toHaveBeenCalledTimes(count);
  await user.click(screen.getByRole('button',{name:'查询'}));
  await waitFor(()=>expect(fetcher).toHaveBeenCalledTimes(count+1));
  expect(fetcher.mock.calls.at(-1)?.[0]).toContain('pickupDate=2026-12-14');
  await user.click(screen.getByRole('button',{name:'查询'}));
  await waitFor(()=>expect(fetcher).toHaveBeenCalledTimes(count+2));
});

it('discards late results when account changes and never shows a denied list as empty',async()=>{
  let finish!: (r:Response)=>void;
  const fetcher=vi.fn().mockResolvedValueOnce(json(data)).mockImplementationOnce(()=>new Promise<Response>(r=>{finish=r;}))
    .mockResolvedValueOnce(new Response('{}',{status:403}));
  vi.stubGlobal('fetch',fetcher);
  mount();
  await screen.findByText(row.productTitle);
  const select=screen.getByLabelText('采购账号');
  fireEvent.change(select,{target:{value:'TEST_A'}});
  fireEvent.change(select,{target:{value:'TEST_B'}});
  await waitFor(()=>expect(fetcher).toHaveBeenCalledTimes(3));
  finish(json(data));
  expect(await screen.findByText(/403/)).toBeVisible();
  expect(screen.queryByText(row.productTitle)).toBeNull();
  expect(screen.queryByText(/没有匹配记录/)).toBeNull();
});

it('rejects malformed lists and unsafe links',()=>{
  const newer='2026-12-15T13:00:00+08:00';
  const detail=decodeDetail({code:0,data:{record:{...row,capturedAt:newer,detailUrl:null},related:[],order:null}},
    new Headers({'X-Refund-As-Of':newer}));
  expect(detail.asOf).toBe(newer);
  expect(()=>decodeList({code:0,data:{...data,records:[{orderNo:'TEST'}]}})).toThrow();
  expect(()=>decodeDetail({code:0,data:{record:{...row,detailUrl:'https://dispute.1688.com.evil/'},related:[],order:null}})).toThrow();
});

it('respects a retry fence and reports clipboard failure',async()=>{
  const user=userEvent.setup({ delay: null });
  vi.spyOn(navigator.clipboard,'writeText').mockRejectedValueOnce(new Error('denied'));
  const fetcher=vi.fn().mockResolvedValueOnce(new Response('{}',{status:429,headers:{'Retry-After':'1'}}))
    .mockResolvedValueOnce(json(data));
  vi.stubGlobal('fetch',fetcher);
  mount();
  expect(await screen.findByText(/429/)).toBeVisible();
  expect(screen.getByRole('button',{name:'刷新'})).toBeDisabled();
  expect(fetcher).toHaveBeenCalledTimes(1);
  await waitFor(()=>expect(screen.getByRole('button',{name:'刷新'})).toBeEnabled(),{timeout:3000});
  await user.click(screen.getByRole('button',{name:'刷新'}));
  expect(await screen.findByText(row.productTitle,{}, {timeout:3000})).toBeVisible();
  expect(fetcher).toHaveBeenCalledTimes(2);
  await user.click(screen.getByLabelText('复制采购单号 '+row.orderId));
  expect(await screen.findByText(/复制失败/)).toBeVisible();
});

it('只挂载可视窗口内的退款行并暴露总行数',async()=>{
  const records=Array.from({length:40},(_,index)=>({...row,refundId:`TEST_REFUND_${index}`,productTitle:`TEST_PRODUCT_${index}`}));
  const many={...data,records,total:records.length,orderTotal:records.length};
  vi.stubGlobal('fetch',vi.fn(async()=>json(many)));
  mount();
  const grid=await screen.findByRole('grid',{name:'1688 退款'});
  expect(grid).toHaveAttribute('aria-rowcount','41');
  expect(within(grid).getAllByRole('row').length).toBeLessThan(records.length);
  expect(within(grid).getByText('TEST_PRODUCT_0')).toBeVisible();
  expect(within(grid).queryByText('TEST_PRODUCT_39')).toBeNull();
});

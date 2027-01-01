import { Button, Drawer, Input, Table } from '@heroui/react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import type { PageProps } from '../../shared/contracts';
import PageIntro from '../../shared/PageIntro';
import OffsetPagination from '../../shared/OffsetPagination';
import { ReadToast } from '../../shared/read-toast';
import { openDatePicker } from '../../shared/date-input';
import { useOperationToast } from '../../shared/operation-toast';
import { useRealtimeRead, type RealtimeReadResult } from '../../shared/realtime';
import { decodeList, decodeDetail, decodeLogs, results, type Refund } from './decode';
import './style.css';

const base = '/v2/alibaba/refunds';
const defaults = { accountId:'', scope:'today', titleType:'', pickupDate:'', multipleOnly:false, q:'', offset:0 };
const scopes = {today:'今日',older:'历史',all:'全部'};
const fmt = new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai', dateStyle:'short', timeStyle:'medium'});
const time = (s: string | null) => s ? fmt.format(new Date(s)) : '—';
const captured = (s:string|null, asOf:string) => s && Date.parse(s)<=Date.parse(asOf) ? time(s) : '时间待核实';
const status = (s:string|null) => s || '平台状态未提供';
function Feedback({read,name}:{read:RealtimeReadResult<unknown>;name:string}) {
  return <><ReadToast loading={read.loading} title={'加载'+name+'中…'}/>
    <ReadToast title={name+'不可用'} error={read.error} retry={read.retry} blocked={read.blocked} retryLabel="重试"/></>;
}
function Product({row:r}:{row:Refund}) {
  return <div className="ar-product"><span aria-hidden="true">无图</span><div>
    <strong>{r.productTitle || '商品未提供'}</strong>
    <div>{r.sellerName || '商家未提供'} · {r.kindCount ?? '—'} 款 / {r.itemCount ?? '—'} 件</div>
    <small>账号 {r.accountId}</small></div></div>;
}
function Numbers({row}:{row:Refund}) {
  const toast=useOperationToast();
  async function copy(id:string) {
    try { await navigator.clipboard.writeText(id); toast.success('已复制单号'); }
    catch { toast.failure('复制失败，请选中单号手动复制'); }
  }
  return <>{([['退款',row.refundId],['采购',row.orderId]] as const).map(([label,id])=>
    <div className="ar-id" key={label}>{label} <span>{id || '—'}</span>
    {id && <Button size="sm" variant="ghost" aria-label={'复制'+label+'单号 '+id} onPress={()=>void copy(id)}>复制</Button>}</div>)}</>;
}
const pickup = (r:Refund) => r.pickup ? r.pickup.date+' '+r.pickup.start+'–'+r.pickup.end : '—';

export default function AlibabaRefunds({bootstrap}:PageProps) {
  const root=bootstrap.rootPath;
  const [filters,set]=useState(defaults);
  const [pickupDraft,setPickupDraft]=useState('');
  const [revision,setRevision]=useState(0);
  const [input,type]=useState('');
  const [selected,select]=useState<{accountId:string;refundId:string}|null>(null);
  const [showLogs,show]=useState(false);
  const [logInput,setLogInput]=useState('');
  const [logAccount,setLogAccount]=useState('');
  const panel=useRef<HTMLElement>(null);
  const {accountId,scope,offset,q}=filters;
  const params=new URLSearchParams();
  for(const [k,v] of Object.entries(filters)) if(v!=='' && v!==false) params.set(k,String(v));
  const list=useRealtimeRead({root,path:base+'?'+params,revision,decode:decodeList});
  const detail=useRealtimeRead({root,path:selected ? base+'/detail?'+new URLSearchParams(selected):null,decode:decodeDetail});
  const logs=useRealtimeRead({root,path:showLogs ? base+'/logs'+(logAccount?'?'+new URLSearchParams({accountId:logAccount}):''):null,decode:decodeLogs});
  const data=list.data, d=detail.data;
  const catalog=useRef<string[]>([]);
  useEffect(()=>{if(data) catalog.current=data.accounts;},[data]);
  const change = useCallback((patch:Partial<typeof defaults>) => { set(f=>({...f,offset:0,...patch})); }, []);
  function reset(next=accountId,range='today') {
    type(''); select(null); show(false); setPickupDraft(''); set({...defaults,accountId:next,scope:range});
  }
  useEffect(()=>{
    if(input.trim()===q) return;
    const timer=setTimeout(()=>change({q:input.trim()}),300);
    return ()=>clearTimeout(timer);
  },[input,q,change]);
  useEffect(()=>{
    if(data && offset && offset>=data.total) change({});
  },[data,offset,change]);
  return <div className="erp-page ar-page">
    <PageIntro eyebrow="数据工具" title="1688 退款核对" description="仅展示平台最后采集状态。今日未采到不代表退款结束。时间均为北京时间。">
      <Button variant="secondary" onPress={()=>{setLogAccount(accountId);setLogInput(accountId);show(true);}}>采集日志</Button>
      <Button onPress={list.retry} isDisabled={list.loading||list.blocked}>刷新</Button>
    </PageIntro>
    <section className="erp-panel ar-panel" ref={panel}>
      <div className="erp-toolbar">
        <select aria-label="采购账号" className="erp-select" value={accountId} onChange={e=>reset(e.target.value)}>
          <option value="">全部采购账号</option>
          {(data?.accounts??catalog.current).map(a=><option key={a}>{a}</option>)}
        </select>
        <span>最近采集 {time(data?.summary.lastCapturedAt??null)}</span>
        <span>最近新增入库 {time(data?.summary.lastCreatedAt??null)}</span>
      </div>
      <div className="erp-toolbar">
        {(Object.keys(scopes) as (keyof typeof scopes)[]).map(key=>
          <Button key={key} aria-pressed={scope===key} variant={scope===key?'primary':'secondary'}
            onPress={()=>reset(accountId,key)}>{scopes[key]} {data?.summary[key]??'—'}</Button>)}
        {!!data?.summary.unknown && <span>时间待核实 {data.summary.unknown} 笔（仅全部可见）</span>}
      </div>
      <div className="erp-toolbar">
        <Input type="search" aria-label="搜索退款" placeholder="退款号、采购单号、商品或商家" maxLength={100} value={input}
          onChange={e=>type(e.target.value)} onKeyDown={e=>{if(e.key==='Enter'&&!e.nativeEvent.isComposing) change({q:input.trim()});}}/>
        <select className="erp-select" aria-label="平台状态" value={filters.titleType} onChange={e=>change({titleType:e.target.value})}>
          <option value="">全部平台状态</option>
          {(data?.statusOptions??(filters.titleType?[filters.titleType]:[])).map(t=><option key={t}>{t}</option>)}
        </select>
        <label htmlFor="refund-pickup-date">取件日 <Input id="refund-pickup-date" type="date" value={pickupDraft} onClick={openDatePicker} onChange={e=>setPickupDraft(e.target.value)}/></label>
        <label><input type="checkbox" checked={filters.multipleOnly} onChange={e=>change({multipleOnly:e.target.checked})}/> 一单多退</label>
        <Button onPress={()=>{change({pickupDate:pickupDraft});setRevision(value=>value+1);}}>查询</Button>
        <Button variant="ghost" onPress={()=>reset()}>重置</Button>
      </div>
      <Feedback read={list} name="退款列表"/>
      {data && <><strong>{data.total} 笔退款 · {data.orderTotal} 个采购单</strong>
      {!data.total ? <div className="erp-table-empty">没有匹配记录 <Button onPress={()=>reset(accountId,'all')}>查看全部</Button></div> :
      <VirtualizedTable variant="secondary" className="erp-table" aria-label="1688 退款" contentClassName="min-w-[85rem] erp-table-content"
        scrollContainerProps={{ className: 'erp-table-scroll', tabIndex: 0, role: 'region', 'aria-label': '退款明细滚动区域' }}>
            <Table.Header className="erp-table-head">
              {['商品与商家','退款号 / 采购单号','同单','最后记录状态','预约取件','最后采集','操作'].map((h,i)=>
                <Table.Column className="erp-table-column" key={h} isRowHeader={i===0} minWidth={[320,312,68,168,204,180,92][i]}>{h}</Table.Column>)}
            </Table.Header>
            <Table.Body className="erp-table-body">
              {data.records.map(r=>{
                const key=encodeURIComponent(JSON.stringify([r.accountId,r.refundId]));
                return <Table.Row className="erp-table-row" key={key} id={key}>
                  <Table.Cell className="erp-table-cell"><Product row={r}/></Table.Cell>
                  <Table.Cell className="erp-table-cell"><Numbers row={r}/></Table.Cell>
                  <Table.Cell className="erp-table-cell">{r.sameOrderCount} 笔</Table.Cell>
                  <Table.Cell className="erp-table-cell">{status(r.titleType)}</Table.Cell>
                  <Table.Cell className="erp-table-cell">{pickup(r)}</Table.Cell>
                  <Table.Cell className="erp-table-cell">{captured(r.capturedAt,data.asOf)}</Table.Cell>
                  <Table.Cell className="erp-table-cell"><Button size="sm" onPress={()=>select({accountId:r.accountId,refundId:r.refundId})}>详情</Button></Table.Cell>
                </Table.Row>;
              })}
            </Table.Body>
      </VirtualizedTable>}
      {data.total>data.limit && <OffsetPagination label="退款分页" offset={offset} pageSize={data.limit} total={data.total}
        onPage={next=>{change({offset:next});panel.current?.scrollIntoView?.();}}/>}</>}
    </section>
    <Drawer.Backdrop isOpen={!!selected} onOpenChange={open=>{if(!open)select(null);}}>
      <Drawer.Content placement="right" className="w-full max-w-[36rem]"><Drawer.Dialog>
        <Drawer.Header><Drawer.Heading>退款详情</Drawer.Heading><Drawer.CloseTrigger aria-label="关闭退款详情"/></Drawer.Header>
        <Drawer.Body className="ar-body"><Feedback read={detail} name="退款详情"/>
          {d && <><Product row={d.record}/><Numbers row={d.record}/>
            <p>{status(d.record.titleType)} · 最后采集 {captured(d.record.capturedAt,d.asOf??data?.asOf??'')}</p>
            <p>预约取件 {pickup(d.record)}</p>
            <p>{d.order ? '采购单 '+(d.order.statusLabel??'—')+' · 下单 '+time(d.order.orderedAt)+(d.order.hasDetail?' · 已采集详情':' · 暂无详情'):'未匹配采购单'}</p>
            {d.record.detailUrl && <a href={d.record.detailUrl} target="_blank" rel="noopener noreferrer">在 1688 查看争议详情</a>}
            <h3>同单其他退款</h3>
            {!d.related.length && '暂无关联记录'}
            {d.related.map(r=><Button key={r.refundId} variant="secondary" onPress={()=>select({accountId:d.record.accountId,refundId:r.refundId})}>
              {r.refundId} · {status(r.titleType)} · {captured(r.capturedAt,d.asOf??data?.asOf??'')}</Button>)}
          </>}
        </Drawer.Body>
      </Drawer.Dialog></Drawer.Content>
    </Drawer.Backdrop>
    <Drawer.Backdrop isOpen={showLogs} onOpenChange={show}>
      <Drawer.Content placement="right" className="w-full max-w-[36rem]"><Drawer.Dialog>
        <Drawer.Header><Drawer.Heading>采集日志</Drawer.Heading><Drawer.CloseTrigger aria-label="关闭日志"/></Drawer.Header>
        <Drawer.Body className="ar-body">
          <p>单页写入含更新，不能累加为退款笔数，也不代表完整同步。缺少日志不代表未运行。</p>
          <form className="erp-toolbar" onSubmit={e=>{
            e.preventDefault();
            if (logs.blocked) return;
            const next = logInput.trim();
            if (next !== logAccount) setLogAccount(next);
            else if (!logs.loading) logs.retry();
          }}>
            <Input aria-label="日志账号" placeholder="输入采购账号，留空查全部" maxLength={128} value={logInput} onChange={e=>setLogInput(e.target.value)}/>
            <Button type="submit" isDisabled={logs.blocked || (logs.loading && logInput.trim() === logAccount)}>查询日志</Button>
          </form>
          <p>当前范围 · {logAccount || '全部采购账号'}</p>
          <Feedback read={logs} name="采集日志"/>
          {logs.data?.length===0 && '暂无日志'}
          {logs.data?.map((e)=><div key={`${e.accountId}-${e.receivedAt}-${e.capturedAt}-${e.result}`}><strong>{e.accountId} · {results[e.result]} {e.result==='processed'?e.rowsWritten+' 行':''}</strong>
            <p>接收 {time(e.receivedAt)} · 采集 {time(e.capturedAt)}</p></div>)}
        </Drawer.Body>
      </Drawer.Dialog></Drawer.Content>
    </Drawer.Backdrop>
  </div>;
}

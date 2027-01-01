import { Button, Input, Label, TextField } from '@heroui/react';
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { ApiError, requestJson } from '../../shared/api/client';
import type { PageProps } from '../../shared/contracts';
import { useOperationToast } from '../../shared/operation-toast';
import './qc.css';

const labels = ['通过', '可修复', '不通过'] as const;
type Verdict = typeof labels[number];
const progress = { queued: '排队中', running: '检测中', done: '完成', error: '处理失败', expired: '租约过期' };
type Phase = keyof typeof progress;
interface NodeInfo {
  nodeId: string; name: string; enabled: boolean; online: boolean; seen: string;
  info: { gpu: string; freeMiB: number; pending: number; status: string; version: string };
}
interface Settings { minimum: number; maxJoins: number; requireReference: boolean; autoRepair: boolean }
interface Job {
  jobId: string; name: string; nodeId: string | null; state: Phase; expired: boolean;
  videoId: number | null; referenceId: number | null; target: string | null;
  attempts: number; settings: Settings; created: string;
  result: null | { initial: Verdict; final: Verdict; reason: string; seconds: number; version: string;
    retained: number; rechecked: boolean; incidents: { start: number; end: number; reason: string }[]; error?: string };
  review: {verdict: Verdict; note: string; revision: number} | null;
}
interface Dashboard {
  jobs: Job[]; nodes: NodeInfo[]; counts: Partial<Record<Verdict, number>>; states: Partial<Record<Phase, number>>;
  quality: { count: number; correct: number; problems: number; missed: number; accuracy: number | null; missRate: number | null };
  admin: boolean; canReview: boolean; canSubmit: boolean; total: number;
}
type Preview = { video?: string; source?: string; proof?: string };
const api = '/v2/video-qc/';
const date = (value: string) => new Date(value).toLocaleString('zh-CN', { hour12: false });
const errorText = (e: unknown) => e instanceof ApiError && e.status === 403 ? '当前账号没有此权限'
  : e instanceof ApiError && e.status === 409 ? '任务已更新，请刷新后重试'
  : e instanceof ApiError && e.status === 422 ? '请检查视频、商品图和任务配置' : '未确认操作结果，请刷新核对';

export default function QualityControl({ bootstrap }: PageProps) {
  const root = bootstrap.rootPath;
  const notify = useOperationToast();
  const [data, setData] = useState<Dashboard>();
  const [tab, setTab] = useState<'jobs'|'nodes'>('jobs');
  const [filter, setFilter] = useState('');
  const [offset, setOffset] = useState(0);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [current, setCurrent] = useState<Job>();
  const [preview, setPreview] = useState<Preview>();
  const [note, setNote] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  const source = useRef<HTMLVideoElement>(null);
  const seq = useRef(0);
  const refresh = useCallback(async () => {
    const n = ++seq.current;
    setLoading(true);
    try {
      const response = await requestJson<Dashboard>(root, api + 'dashboard?offset=' + offset + '&limit=40' + filter);
      if (n === seq.current) setData(response.data);
    } catch (e) { if (n === seq.current) notify.failure(errorText(e)); }
    finally { if (n === seq.current) setLoading(false); }
  }, [root, offset, filter, notify]);
  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => { if (!document.hidden && !dialog.current?.open) void refresh(); }, 30000);
    return () => { ++seq.current; window.clearInterval(timer); };
  }, [refresh]);
  useEffect(() => {
    if (!current) return;
    const controller = new AbortController();
    setPreview(undefined); setNote(current.review?.note ?? '');
    dialog.current?.showModal();
    requestJson<Preview>(root, api + 'jobs/' + current.jobId + '/preview', {signal:controller.signal})
      .then(r => { if (!controller.signal.aborted) setPreview(r.data); })
      .catch(() => { if (!controller.signal.aborted) { setPreview({}); notify.failure('无法加载预览'); } });
    return () => controller.abort();
  }, [root, current, notify]);
  async function write(path: string, body: unknown, message: string) {
    if (busy) return;
    setBusy(true);
    try {
      await requestJson(root, api + path, { method: 'POST', body: JSON.stringify(body) });
      dialog.current?.close();
      notify.success(message);
      await refresh();
    } catch (e) { notify.failure(errorText(e), undefined, { uncertain: !(e instanceof ApiError) || e.status >= 500 }); }
    finally { setBusy(false); }
  }
  function create(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    void write('jobs', { jobId: crypto.randomUUID().replaceAll('-', ''), videoId: Number(f.get('video')),
      referenceId: Number(f.get('ref')) || null, target: f.get('node') || null,
      settings: { minimum: Number(f.get('minimum')), maxJoins: f.has('join') ? 1 : 0,
        requireReference: f.has('require'), autoRepair: f.has('repair') } }, '已加入质检队列');
  }
  const name = (id: string|null) => data?.nodes.find(n => n.nodeId === id)?.name ?? '—';
  return <div className="qc-page">
    <div className="qc-bar">
      <Button variant={tab === 'jobs' ? 'primary' : 'secondary'} aria-pressed={tab==='jobs'} onPress={() => setTab('jobs')}>质检任务</Button>
      <Button variant={tab === 'nodes' ? 'primary' : 'secondary'} aria-pressed={tab==='nodes'} onPress={() => setTab('nodes')}>边缘节点</Button>
      <Button variant="ghost" isPending={loading} onPress={() => void refresh()}>刷新</Button>
    </div>
    {data && tab === 'nodes' && <section><h2>边缘计算节点</h2>
      {!data.nodes.length && <p>尚未收到节点心跳</p>}
      <div className="qc-grid">{data.nodes.map(n => <article key={n.nodeId}>
        <h3>{n.name} · {n.online ? '在线' : '离线'}</h3>
        <p>{n.enabled ? '已启用' : '未启用'} · {n.info.status} · 本地排队 {n.info.pending}</p>
        <p>{n.info.gpu} · 可用 {n.info.freeMiB} MiB</p>
        <small>{n.info.version} · {date(n.seen)}<br/>{n.nodeId}</small>
        {data.admin && <Button variant="secondary" isDisabled={busy} onPress={() => void write('nodes/'+n.nodeId,
          {enabled: !n.enabled}, '节点状态已更新')}>{n.enabled ? '停用节点' : '启用节点'}</Button>}
      </article>)}</div>
    </section>}
    {data && tab === 'jobs' && <>
      {data.canSubmit && <details><summary>新建质检任务</summary>
        <form className="qc-bar" onSubmit={create}>
          <TextField name="video" isRequired><Label>视频资产 ID</Label><Input pattern="[1-9][0-9]*" /></TextField>
          <TextField name="ref"><Label>商品图资产 ID</Label><Input pattern="[1-9][0-9]*" /></TextField>
          <label>最少秒数<input name="minimum" type="number" defaultValue={8} min={1} max={120} step={0.1} required /></label>
          <label>节点<select name="node"><option value="">任意启用节点</option>{data.nodes.filter(n=>n.enabled).map(n=>
            <option value={n.nodeId} key={n.nodeId}>{n.name}</option>)}</select></label>
          <label><input type="checkbox" name="require" />必须有商品图</label>
          <label><input type="checkbox" name="repair" defaultChecked />自动修复</label>
          <label><input type="checkbox" name="join" defaultChecked />允许一次拼接</label>
          <Button type="submit" isPending={busy}>加入队列</Button>
        </form></details>}
      {data.quality?.count>0 && <div className="qc-bar">
        <strong>原片复核 {data.quality.count} 条</strong>
        <span>初判一致 {data.quality.correct} 条（{data.quality.accuracy}%）</span>
        {data.quality.missRate!==null && <span>漏检 {data.quality.missed} / {data.quality.problems}（{data.quality.missRate}%）</span>}
      </div>}
      <fieldset className="qc-bar" aria-label="全部任务筛选">
        <Button variant={!filter?'primary':'secondary'} onPress={() => {setOffset(0);setFilter('');}}>全部</Button>
        {labels.map(v => <Button key={v} variant={filter==='&verdict='+v?'primary':'secondary'}
          onPress={() => {setOffset(0);setFilter('&verdict='+v);}}>{v} {data.counts[v] ?? 0}</Button>)}
        {(['queued','running','expired','error'] as const).map(s => <Button key={s} variant={filter==='&state='+s?'primary':'secondary'}
          onPress={() => {setOffset(0);setFilter('&state='+s);}}>{progress[s]} {data.states[s] ?? 0}</Button>)}
      </fieldset>
      {/* biome-ignore lint/a11y/noNoninteractiveTabindex: .qc-table 是 overflow:auto 的滚动区域，tabIndex 让键盘可以聚焦并滚动表格 */}
      <section className="qc-table" tabIndex={0} aria-label="质检任务列表"><table>
        <thead><tr>{['视频','节点','进度','初判','最终','人工复核','耗时','操作'].map(t=><th key={t}>{t}</th>)}</tr></thead>
        <tbody>{data.jobs.map(j=><tr key={j.jobId}>
          <td>{j.name}<small>{date(j.created)}</small></td><td>{name(j.nodeId ?? j.target)}</td>
          <td>{j.expired?'租约已过期':progress[j.state]}</td><td>{j.result?.initial ?? '—'}</td>
          <td data-outcome={j.result?.final}>{j.result?.final ?? '—'}</td><td>{j.review?.verdict ?? '—'}</td>
          <td>{j.result?.seconds!==undefined?j.result.seconds.toFixed(1)+' 秒':'—'}</td>
          <td><Button variant="secondary" onPress={() => setCurrent(j)}>查看</Button></td>
        </tr>)}</tbody></table></section>
      <div className="qc-bar">共 {data.total} 条
        <Button variant="ghost" isDisabled={!offset || loading} onPress={()=>setOffset(offset-40)}>上一页</Button>
        <Button variant="ghost" isDisabled={offset+40>=data.total || loading} onPress={()=>setOffset(offset+40)}>下一页</Button></div>
    </>}
    <dialog ref={dialog} onClose={()=>setCurrent(undefined)} aria-label="质检详情">
      {current && <><div className="qc-bar"><h2>{current.name}</h2><Button variant="secondary" onPress={()=>dialog.current?.close()}>关闭</Button></div>
        <p>{current.result?.error ?? current.result?.reason ?? progress[current.state]}</p>
        {current.result?.version && <p>{current.result.version} · 保留 {current.result.retained.toFixed(2)} 秒
          {current.result.rechecked?' · 已复检':''}</p>}
        <div className="qc-media">
          {/* biome-ignore lint/a11y/useMediaCaption: 仓库没有字幕文件，视频是质检素材原片，硬加空 track 是假数据 */}
          {preview?.source && <video aria-label="原片" controls ref={source} src={preview.source} />}
          {/* biome-ignore lint/a11y/useMediaCaption: 仓库没有字幕文件，视频是质检成片，硬加空 track 是假数据 */}
          {preview?.video && <video aria-label="通过成片" controls src={preview.video} />}
          {preview?.proof && <img alt="模型检查时段截图" src={preview.proof} />}</div>
        <div className="qc-bar">{current.result?.incidents?.map(i=><Button key={i.start} variant="secondary"
          isDisabled={!preview?.source} onPress={()=>{if(source.current){source.current.currentTime=Math.max(0,i.start-0.5);void source.current.play();}}}>
          {i.start.toFixed(1)}–{i.end.toFixed(1)} 秒 · {i.reason}</Button>)}</div>
        {current.state==='done' && data?.canReview && <><TextField value={note} onChange={setNote} maxLength={500}>
          <Label>原片人工复核意见</Label><Input /></TextField>
          <div className="qc-bar">{labels.map(v=><Button key={v} isDisabled={busy} variant="secondary"
            onPress={()=>void write('jobs/'+current.jobId+'/review',{verdict:v,note,revision:current.review?.revision??0},'复核已保存')}>原片{v}</Button>)}</div></>}
        {data?.canSubmit && current.videoId && ['done','error'].includes(current.state) && <Button isDisabled={busy}
          onPress={()=>void write('jobs',{jobId:crypto.randomUUID().replaceAll('-',''),videoId:current.videoId,
            referenceId:current.referenceId,target:current.target,settings:{...current.settings,autoRepair:true}},'已提交新任务')}>重新检测并尝试修复</Button>}
      </>}
    </dialog>
  </div>;
}

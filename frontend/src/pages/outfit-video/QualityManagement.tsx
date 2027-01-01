import { Button, Chip } from '@heroui/react';
import { useRef, useState } from 'react';
import { ReadToast } from '../../shared/read-toast';
import { decodeQcDashboard, decodeQcPreview, qcStateLabels, type QcJob } from './contracts';
import { useRead } from './requests';

const verdicts = ['通过', '可修复', '不通过'] as const;
const states = ['queued', 'running', 'expired', 'error'] as const;

function QualityEvidence({ job, root }: { job: QcJob; root: string }) {
  const [open, setOpen] = useState(false);
  const preview = useRead(root, open ? `/v2/video-qc/jobs/${encodeURIComponent(job.jobId)}/preview` : null, 0, decodeQcPreview, 0);
  const source = useRef<HTMLVideoElement>(null);

  return <details onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>证据与异常</summary>
    <ReadToast loading={preview.loading} title="正在读取质检证据" />
    <ReadToast title="质检证据读取失败" error={preview.error} retry={preview.retry} blocked={preview.blocked} />
    <div className="ov-evidence">
      {/* biome-ignore lint/a11y/useMediaCaption: 仓库没有字幕文件，原片视频没有字幕轨道可挂 */}
      {preview.data?.source && <video ref={source} aria-label={`${job.name} 原片`} controls preload="metadata" src={preview.data.source} />}
      {/* biome-ignore lint/a11y/useMediaCaption: 仓库没有字幕文件，修复副本视频没有字幕轨道可挂 */}
      {preview.data?.video && <video aria-label={`${job.name} 修复副本`} controls preload="metadata" src={preview.data.video} />}
      {preview.data?.proof && <img src={preview.data.proof} alt={`${job.name} 机器质检截图`} />}
      {open && preview.data && !preview.data.source && !preview.data.video && !preview.data.proof && <p>当前任务没有可展示的媒体证据。</p>}
    </div>
    {job.result && <p>{job.result.version || '未返回模型版本'} · 保留 {job.result.retained} 秒{job.result.rechecked ? ' · 已自动复检' : ''}</p>}
    {job.result?.incidents.length ? <div className="ov-incidents">{job.result.incidents.map((incident) =>
      <Button key={`${incident.start}-${incident.end}`} size="sm" variant="secondary" isDisabled={!preview.data?.source}
        onPress={() => {
          if (!source.current) return;
          source.current.currentTime = Math.max(0, incident.start - 0.5);
          void source.current.play();
        }}>{incident.start}–{incident.end} 秒 · {incident.reason}</Button>)}</div>
      : <p className="ov-muted">未返回异常时段。</p>}
  </details>;
}

export default function QualityManagement({ root }: { root: string }) {
  const [offset, setOffset] = useState(0);
  const [filter, setFilter] = useState('');
  const dashboard = useRead(root, `/v2/video-qc/dashboard?limit=40&offset=${offset}${filter}`, 0, decodeQcDashboard);
  const data = dashboard.data;
  const nodeNames = new Map(data?.nodes.map((node) => [node.nodeId, node.name]));

  function chooseFilter(next: string) {
    setOffset(0);
    setFilter(next);
  }

  return <div className="ov-stack">
    <ReadToast loading={dashboard.loading} title="正在读取边缘质检任务" />
    <ReadToast title="质检任务读取失败" error={dashboard.error} retry={dashboard.retry} blocked={dashboard.blocked} />
    <section className="ov-card" aria-labelledby="ov-quality-title">
      <div className="ov-card-header"><h2 id="ov-quality-title">机器质检任务</h2><Button variant="ghost" onPress={dashboard.retry}>刷新</Button></div>
      <p className="ov-muted">初判、最终结论与修复状态来自边缘 QC 回执；证据按任务实时读取。</p>
      <fieldset className="ov-filter-bar" aria-label="质检结果筛选">
        <Button size="sm" variant={!filter ? 'primary' : 'secondary'} onPress={() => chooseFilter('')}>全部</Button>
        {verdicts.map((verdict) => <Button key={verdict} size="sm" variant={filter === `&verdict=${encodeURIComponent(verdict)}` ? 'primary' : 'secondary'}
          onPress={() => chooseFilter(`&verdict=${encodeURIComponent(verdict)}`)}>{verdict} {data?.counts[verdict] ?? 0}</Button>)}
        {states.map((state) => <Button key={state} size="sm" variant={filter === `&state=${state}` ? 'primary' : 'secondary'}
          onPress={() => chooseFilter(`&state=${state}`)}>{qcStateLabels[state]} {data?.states[state] ?? 0}</Button>)}
      </fieldset>
      {data && !data.jobs.length && <p className="ov-empty">当前筛选没有质检任务。</p>}
      {/* biome-ignore lint/a11y/noNoninteractiveTabindex: ov-table-wrap 是 overflow:auto 的可滚动表格容器，tabIndex 让键盘能滚动它；section 带 aria-label 作为区域语义 */}
      {data && data.jobs.length > 0 && <section className="ov-table-wrap" aria-label="机器质检任务列表" tabIndex={0}><table>
        <thead><tr><th>视频</th><th>节点</th><th>进度</th><th>初判</th><th>最终</th><th>回执说明</th><th>证据</th></tr></thead>
        <tbody>{data.jobs.map((job) => <tr key={job.jobId}>
          <td><strong>{job.name}</strong><small className="ov-mono ov-break">{job.jobId}</small></td>
          <td>{nodeNames.get(job.nodeId ?? job.target ?? '') ?? job.nodeId ?? job.target ?? '待分配'}</td>
          <td>{job.expired ? '租约过期' : qcStateLabels[job.state] ?? job.state}</td>
          <td>{job.result?.initial ?? '—'}</td>
          <td data-outcome={job.result?.final}>{job.result?.final ?? '—'}</td>
          <td>{job.result?.error ?? job.result?.reason ?? '—'}{job.result ? <small>{job.result.seconds} 秒 · {job.attempts} 次领取</small> : null}</td>
          <td><QualityEvidence job={job} root={root} /></td>
        </tr>)}</tbody>
      </table></section>}
      <div className="ov-pagination">
        <span>共 {data?.total ?? 0} 条</span>
        <Button size="sm" variant="ghost" isDisabled={!offset || dashboard.loading} onPress={() => setOffset((value) => Math.max(0, value - 40))}>上一页</Button>
        <Button size="sm" variant="ghost" isDisabled={offset + 40 >= (data?.total ?? 0) || dashboard.loading} onPress={() => setOffset((value) => value + 40)}>下一页</Button>
      </div>
    </section>

    <section className="ov-card" aria-labelledby="ov-nodes-title">
      <h2 id="ov-nodes-title">边缘计算节点</h2>
      {data && !data.nodes.length && <p className="ov-empty">尚未收到节点心跳。</p>}
      <div className="ov-resource-grid">{data?.nodes.map((node) => <article key={node.nodeId}>
        <div className="ov-node-title"><strong>{node.name}</strong><Chip size="sm">{node.online ? '在线' : '离线'}</Chip></div>
        <p>{node.enabled ? '已启用' : '未启用'} · {node.info.status || '未返回状态'} · 本地排队 {node.info.pending}</p>
        <p>{node.info.gpu || '未返回 GPU'} · 可用 {node.info.freeMiB} MiB</p>
        <small>{node.info.version || '未返回版本'} · {node.seen ? new Date(node.seen).toLocaleString('zh-CN', { hour12: false }) : '未返回心跳时间'}</small>
      </article>)}</div>
    </section>
  </div>;
}

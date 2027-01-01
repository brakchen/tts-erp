import { Button, Chip } from '@heroui/react';
import { useState } from 'react';
import { useOperationToast } from '../../shared/operation-toast';
import { ReadToast } from '../../shared/read-toast';
import DispatchDialog from './DispatchDialog';
import {
  batchStatusLabels,
  decodeBatch,
  decodeBatches,
  jobStatusLabels,
  type Batch,
} from './contracts';
import { useRead } from './requests';

function BatchDetail({ id, root, revision, canWrite, onClose }: {
  id: string;
  root: string;
  revision: number;
  canWrite: boolean;
  onClose: () => void;
}) {
  const [dispatch, setDispatch] = useState<Batch>();
  const [detailRevision, setDetailRevision] = useState(revision);
  const detail = useRead(root, `/v2/video-generation/batches/${encodeURIComponent(id)}`, detailRevision, decodeBatch);
  const notify = useOperationToast();
  const batch = detail.data;

  return <section className="ov-card ov-detail" aria-label={`批次 ${id} 详情`}>
    <ReadToast loading={detail.loading} title="正在读取批次详情" />
    <ReadToast title="批次详情读取失败" error={detail.error} retry={detail.retry} blocked={detail.blocked} />
    <div className="ov-card-header"><h2>批次详情</h2><Button variant="ghost" onPress={onClose}>关闭详情</Button></div>
    {batch && <>
      <p className="ov-mono ov-break">{batch.id}</p>
      <dl className="ov-fact-grid">
        <div><dt>工作流</dt><dd>{batch.workflowId}@{batch.workflowVersion}</dd></div>
        <div><dt>状态</dt><dd>{batchStatusLabels[batch.status] ?? batch.status}</dd></div>
        <div><dt>任务数</dt><dd>{batch.total}</dd></div>
        <div><dt>供应商 Profile</dt><dd>{batch.providerProfileId ?? '—'}</dd></div>
        <div><dt>GPU SKU</dt><dd>{batch.skuName ?? '—'}</dd></div>
        <div><dt>卡数</dt><dd>{batch.gpuCount ?? '—'}</dd></div>
      </dl>
      <fieldset className="ov-status-list" aria-label="任务状态计数">
        {Object.entries(batch.counts).map(([status, count]) => <Chip key={status}>{jobStatusLabels[status] ?? status} {count}</Chip>)}
      </fieldset>
      {canWrite && batch.status === 'PLANNED' && <Button onPress={() => setDispatch(batch)}>继续派发</Button>}

      <h3>生成任务</h3>
      {/* biome-ignore lint/a11y/noNoninteractiveTabindex: .ov-table-wrap 是 overflow:auto 的滚动区域，tabIndex 让键盘可以聚焦并滚动表格 */}
      {batch.jobs?.length ? <section className="ov-table-wrap" aria-label="生成任务列表" tabIndex={0}><table>
        <thead><tr><th>任务 ID</th><th>服装图片</th><th>参考视频</th><th>状态</th><th>当前 Attempt</th><th>异常</th></tr></thead>
        <tbody>{batch.jobs.map((job) => <tr key={job.id}>
          <td className="ov-mono ov-break">{job.id}</td>
          <td>{job.productImage.filename ?? job.productImage.assetId ?? '—'}</td>
          <td>{job.referenceVideo.filename ?? job.referenceVideo.assetId ?? '—'}</td>
          <td>{jobStatusLabels[job.status] ?? job.status}</td>
          <td className="ov-mono ov-break">{job.attemptId ?? '—'}</td>
          <td>{job.error ?? '—'}</td>
        </tr>)}</tbody>
      </table></section> : <p className="ov-muted">当前批次没有任务记录。</p>}

      <h3>GPU 实例与资源</h3>
      {batch.resources?.length ? <div className="ov-resource-grid">{batch.resources.map((resource) => <article key={resource.id}>
        <strong className="ov-mono ov-break">{resource.id}</strong>
        <p>{resource.skuName} · {resource.status}</p>
        <p className="ov-muted ov-break">远端实例 {resource.remoteId ?? '—'}</p>
        {resource.error && <p className="ov-danger">{resource.error}</p>}
      </article>)}</div> : <p className="ov-muted">当前批次没有 GPU 资源记录。</p>}
    </>}
    {dispatch && <DispatchDialog batch={dispatch} root={root} canWrite={canWrite} onClose={() => setDispatch(undefined)}
      onStarted={() => {
        setDispatch(undefined);
        setDetailRevision((value) => value + 1);
        notify.success('批次已启动');
      }} />}
  </section>;
}

export default function GenerationManagement({ root, canWrite }: { root: string; canWrite: boolean }) {
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const [selected, setSelected] = useState<string>();
  const [dispatch, setDispatch] = useState<Batch>();
  const notify = useOperationToast();
  const batches = useRead(root, `/v2/video-generation/batches?limit=30&offset=${offset}`, revision, decodeBatches);
  const rows = batches.data?.items ?? [];

  return <div className="ov-stack">
    <ReadToast loading={batches.loading} title="正在读取生成批次" />
    <ReadToast title="生成批次读取失败" error={batches.error} retry={batches.retry} blocked={batches.blocked} />
    <section className="ov-card" aria-labelledby="ov-generation-title">
      <div className="ov-card-header"><h2 id="ov-generation-title">生成批次与资源</h2><Button variant="ghost" onPress={() => setRevision((value) => value + 1)}>刷新</Button></div>
      {batches.data && !rows.length && <p className="ov-empty">暂无生成批次。可先在「创建生成」保存并派发。</p>}
      {/* biome-ignore lint/a11y/noNoninteractiveTabindex: .ov-table-wrap 是 overflow:auto 的滚动区域，tabIndex 让键盘可以聚焦并滚动表格 */}
      {rows.length > 0 && <section className="ov-table-wrap" aria-label="生成批次列表" tabIndex={0}><table>
        <thead><tr><th>批次 ID</th><th>工作流</th><th>任务数</th><th>任务状态</th><th>批次状态</th><th>操作</th></tr></thead>
        <tbody>{rows.map((batch) => <tr key={batch.id}>
          <td className="ov-mono ov-break">{batch.id}</td>
          <td>{batch.workflowId}@{batch.workflowVersion}</td>
          <td>{batch.total}</td>
          <td><div className="ov-status-list">{Object.entries(batch.counts).map(([status, count]) =>
            <Chip size="sm" key={status}>{jobStatusLabels[status] ?? status} {count}</Chip>)}</div></td>
          <td>{batchStatusLabels[batch.status] ?? batch.status}</td>
          <td><div className="ov-icon-actions">
            <Button size="sm" variant="secondary" aria-label={`查看批次 ${batch.id}`} onPress={() => setSelected(batch.id)}>查看</Button>
            {canWrite && batch.status === 'PLANNED' && <Button size="sm" onPress={() => setDispatch(batch)}>派发</Button>}
          </div></td>
        </tr>)}</tbody>
      </table></section>}
      <div className="ov-pagination">
        <span>共 {batches.data?.total ?? 0} 个批次</span>
        <Button size="sm" variant="ghost" isDisabled={!offset || batches.loading} onPress={() => setOffset((value) => Math.max(0, value - 30))}>上一页</Button>
        <Button size="sm" variant="ghost" isDisabled={offset + 30 >= (batches.data?.total ?? 0) || batches.loading} onPress={() => setOffset((value) => value + 30)}>下一页</Button>
      </div>
    </section>
    {selected && <BatchDetail id={selected} root={root} revision={revision} canWrite={canWrite} onClose={() => setSelected(undefined)} />}
    {dispatch && <DispatchDialog batch={dispatch} root={root} canWrite={canWrite} onClose={() => setDispatch(undefined)}
      onStarted={() => {
        setDispatch(undefined);
        setRevision((value) => value + 1);
        notify.success('批次已启动');
      }} />}
  </div>;
}

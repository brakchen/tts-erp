import { Button, Chip } from '@heroui/react';
import { useState } from 'react';
import PageIntro from '../../shared/PageIntro';
import { useOperationToast } from '../../shared/operation-toast';
import { ReadToast } from '../../shared/read-toast';
import type { PageProps } from '../../shared/contracts';
import DispatchConfirmation from './DispatchConfirmation';
import { decodeBatches, isPendingBatch, statusLabels, type Batch } from './contracts';
import { useRead } from './requests';

export default function VideoGeneration({ bootstrap }: PageProps) {
  const root = bootstrap.rootPath;
  const notify = useOperationToast();
  const canWrite = bootstrap.roleCapabilities?.readwrite === true;
  const [revision, setRevision] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [fallbackBatch, setFallbackBatch] = useState<Batch>();

  const batches = useRead(root, '/v2/video-generation/batches', revision, decodeBatches);
  const items = batches.data?.items ?? [];
  const pending = items.filter(isPendingBatch);
  const selected = selectedId
    ? items.find((batch) => batch.id === selectedId) ?? (fallbackBatch?.id === selectedId ? fallbackBatch : undefined)
    : undefined;

  function openBatch(batch: Batch) {
    setFallbackBatch(batch);
    setSelectedId(batch.id);
  }

  function closeModal() {
    setSelectedId(null);
  }

  return (
    <div className="erp-page space-y-4">
      <PageIntro eyebrow="VIDEO GENERATION" title="视频生成"
        description="确认工作流批次，选择供应商、SKU 与卡数并核对服务端计算的预计完成时间。">
        <Button variant="ghost" className="min-h-11 min-w-11" isDisabled={batches.loading}
          onPress={() => setRevision((n) => n + 1)}>刷新列表</Button>
      </PageIntro>

      {!canWrite && <p role="status">当前为只读权限。</p>}
      <ReadToast loading={batches.loading && !batches.background} title="正在读取待确认批次…" />
      <ReadToast title="批次列表读取失败" error={batches.error} retry={batches.retry} blocked={batches.blocked} />

      <section aria-labelledby="vg-pending-title" className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 id="vg-pending-title" className="erp-section-heading">待确认批次</h2>
          {batches.data && !batches.error && <Chip size="sm" color="default">{pending.length} 个</Chip>}
        </div>
        {batches.data && !batches.error && pending.length === 0 && <p className="rounded-lg border p-4">暂无待确认批次</p>}
        <ul className="grid gap-3" aria-label="待确认批次列表">
          {pending.map((batch) => (
            <li key={batch.id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-4">
              <div className="min-w-0 space-y-1">
                <p className="break-all font-medium">批次 <span className="font-mono text-sm">{batch.id}</span></p>
                <p className="break-all text-sm">工作流 {batch.workflowId} · 版本 {batch.workflowVersion} · 共 {batch.total} 个任务</p>
                <p className="text-sm text-muted">
                  模式 {batch.mode} · 状态 <Chip size="sm" color="default">{statusLabels[batch.status] ?? batch.status}</Chip>
                </p>
              </div>
              {canWrite && (
                <Button className="min-h-11 min-w-11" aria-label={`确认派发 ${batch.id}`} onPress={() => openBatch(batch)}>确认派发</Button>
              )}
            </li>
          ))}
        </ul>
      </section>

      {selected && (
        <DispatchConfirmation batch={selected} root={root} canWrite={canWrite}
          onClose={closeModal} onRefresh={() => setRevision((n) => n + 1)}
          onStarted={(title, description) => {
            closeModal();
            notify.success(title, description);
          }} />
      )}
    </div>
  );
}

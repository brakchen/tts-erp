import { Button, Input, Label, TextField } from '@heroui/react';
import { useEffect, useRef, useState } from 'react';
import { useOperationToast } from '../../shared/operation-toast';
import { ReadToast } from '../../shared/read-toast';
import {
  batchStatusLabels,
  decodeBatch,
  decodeEstimate,
  decodeProviders,
  decodeSkus,
  type Batch,
  type Estimate,
} from './contracts';
import { command, errorText, isUncertainWriteResult, useRead } from './requests';

interface DispatchDialogProps {
  batch: Batch;
  root: string;
  canWrite: boolean;
  onClose: () => void;
  onStarted: () => void;
}

export default function DispatchDialog({ batch, root, canWrite, onClose, onStarted }: DispatchDialogProps) {
  const notify = useOperationToast();
  const dialog = useRef<HTMLDialogElement>(null);
  const estimating = useRef(false);
  const starting = useRef(false);
  const estimateSequence = useRef(0);
  const providers = useRead(root, '/v2/video-generation/providers', 0, decodeProviders, 0);
  const [providerId, setProviderId] = useState('');
  const [areaDraft, setAreaDraft] = useState('');
  const [appliedArea, setAppliedArea] = useState('');
  const [skuRevision, setSkuRevision] = useState(0);
  const [skuName, setSkuName] = useState('');
  const [gpuCount, setGpuCount] = useState(1);
  const [estimate, setEstimate] = useState<Estimate>();
  const [paid, setPaid] = useState(false);
  const [busy, setBusy] = useState<'estimate' | 'start' | false>(false);
  const skuPath = providerId && appliedArea
    ? `/v2/video-generation/providers/${encodeURIComponent(providerId)}/skus?areaName=${encodeURIComponent(appliedArea)}`
    : null;
  const skus = useRead(root, skuPath, skuRevision, decodeSkus, 0);
  const providerRows = providers.data?.items.filter((item) => item.provider === 'aigate' && item.enabled) ?? [];
  const skuRows = skus.data?.items ?? [];
  const selectedSku = skuRows.find((item) => item.skuName === skuName);
  const isLive = batch.mode === 'live';

  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    if (!element.open) element.showModal();
    return () => { if (element.open) element.close(); };
  }, []);

  useEffect(() => {
    if (providerId || !providerRows.length) return;
    const first = providerRows[0];
    setProviderId(first.id);
    setAreaDraft(first.areaName ?? '');
  }, [providerId, providerRows]);

  useEffect(() => {
    if (!skuName && skuRows.length) setSkuName(skuRows[0].skuName);
  }, [skuName, skuRows]);

  function invalidatePlan() {
    estimateSequence.current += 1;
    setEstimate(undefined);
    setPaid(false);
  }

  function chooseProvider(id: string) {
    if (id === providerId) return;
    const profile = providerRows.find((item) => item.id === id);
    setProviderId(id);
    setAreaDraft(profile?.areaName ?? '');
    setAppliedArea('');
    setSkuName('');
    setGpuCount(1);
    invalidatePlan();
  }

  function querySkus() {
    const area = areaDraft.trim();
    if (!providerId || !area || busy) {
      if (!area) notify.warning('请填写供应商区域');
      return;
    }
    invalidatePlan();
    setSkuName('');
    setGpuCount(1);
    setAppliedArea(area);
    setSkuRevision((value) => value + 1);
  }

  async function runEstimate() {
    if (!canWrite || estimating.current || starting.current || !providerId || !skuName || gpuCount < 1) return;
    estimating.current = true;
    setBusy('estimate');
    const sequence = ++estimateSequence.current;
    const closePending = notify.pending('正在计算预计时间');
    try {
      const response = await command<unknown>(root, `/v2/video-generation/batches/${encodeURIComponent(batch.id)}/estimate`, 'POST', {
        providerProfileId: providerId, skuName, gpuCount,
      });
      if (sequence === estimateSequence.current) setEstimate(decodeEstimate(response));
    } catch (error) {
      if (sequence === estimateSequence.current) {
        setEstimate(undefined);
        notify.failure('预计时间计算失败', errorText(error));
      }
    } finally {
      closePending();
      estimating.current = false;
      setBusy(false);
    }
  }

  async function runStart() {
    if (!canWrite || starting.current || estimating.current || !estimate || (isLive && !paid)) return;
    starting.current = true;
    setBusy('start');
    const closePending = notify.pending('正在启动生成批次', batch.id);
    try {
      await command(root, `/v2/video-generation/batches/${encodeURIComponent(batch.id)}/start`, 'POST', {
        providerProfileId: providerId, skuName, gpuCount, confirmPaid: isLive ? paid : false,
      });
      onStarted();
    } catch (error) {
      if (isUncertainWriteResult(error)) {
        try {
          const fresh = decodeBatch(await command(root, `/v2/video-generation/batches/${encodeURIComponent(batch.id)}`, 'GET'));
          if (['ACTIVE', 'RUNNING', 'SUCCEEDED'].includes(fresh.status)) {
            onStarted();
            return;
          }
          notify.failure('启动结果未确认', `原批次当前状态：${batchStatusLabels[fresh.status] ?? fresh.status}。请核对后再操作。`, { uncertain: true });
        } catch {
          notify.failure('启动结果未确认', '原批次状态读取失败，请刷新核对后再操作。', { uncertain: true });
        }
      } else {
        notify.failure('批次启动失败', errorText(error));
      }
    } finally {
      closePending();
      starting.current = false;
      setBusy(false);
    }
  }

  const maxGpu = Math.max(1, Math.min(8, selectedSku?.maxGpuCount ?? 8));
  const startDisabled = !canWrite || Boolean(busy) || !providerId || !skuName || !estimate
    || gpuCount < 1 || gpuCount > maxGpu || (isLive && !paid);

  function requestClose() {
    if (busy) return;
    dialog.current?.close();
    onClose();
  }

  return <dialog ref={dialog} className="ov-native-dialog" aria-labelledby="ov-dispatch-title"
    onCancel={(event) => { event.preventDefault(); requestClose(); }}>
    <div className="ov-dialog-head">
      <h1 id="ov-dispatch-title">确认批次派发</h1>
      <Button variant="ghost" autoFocus isDisabled={Boolean(busy)} onPress={requestClose}>关闭</Button>
    </div>
    <p className="ov-mono ov-break">{batch.id}</p>
    <p>{batch.workflowId}@{batch.workflowVersion} · {batch.total} 个任务 · {batchStatusLabels[batch.status] ?? batch.status}</p>
    <ReadToast loading={providers.loading} title="正在读取智算云扉配置" />
    <ReadToast title="供应商配置读取失败" error={providers.error} retry={providers.retry} blocked={providers.blocked} />
    <ReadToast loading={skus.loading} title="正在读取 GPU SKU" />
    <ReadToast title="GPU SKU 读取失败" error={skus.error} retry={skus.retry} blocked={skus.blocked} />

    <div className="ov-dispatch-form">
      <label>供应商 Profile
        <select value={providerId} disabled={Boolean(busy)} onChange={(event) => chooseProvider(event.target.value)}>
          {!providerRows.length && <option value="">暂无已启用的智算云扉配置</option>}
          {providerRows.map((profile) => <option key={profile.id} value={profile.id}>智算云扉 · {profile.id}</option>)}
        </select>
      </label>
      <TextField value={areaDraft} onChange={(value) => { setAreaDraft(value); invalidatePlan(); }} isDisabled={Boolean(busy) || !providerId}>
        <Label>区域 areaName</Label><Input placeholder="填写供应商区域" />
      </TextField>
      <Button variant="secondary" isDisabled={Boolean(busy) || !providerId} onPress={querySkus}>查询 SKU</Button>
      <label>GPU SKU
        <select value={skuName} disabled={Boolean(busy) || !skuRows.length} onChange={(event) => { setSkuName(event.target.value); setGpuCount(1); invalidatePlan(); }}>
          {!skuRows.length && <option value="">{appliedArea ? '该区域未返回可选 SKU' : '请先查询 SKU'}</option>}
          {skuRows.map((sku) => <option key={sku.skuName} value={sku.skuName}>{sku.skuName}</option>)}
        </select>
      </label>
      <TextField value={String(gpuCount)} onChange={(value) => { setGpuCount(Number(value)); invalidatePlan(); }} isDisabled={Boolean(busy) || !skuName}>
        <Label>卡数（最多 {maxGpu} 卡）</Label><Input type="number" min={1} max={maxGpu} step={1} />
      </TextField>
    </div>
    {selectedSku && <p className="ov-muted">规格 {selectedSku.vmSize ?? '—'} · 价格 {selectedSku.price ?? '—'}</p>}
    {skus.data?.note && <p className="ov-muted ov-small">{skus.data.note}</p>}
    <Button variant="secondary" isPending={busy === 'estimate'}
      isDisabled={!canWrite || Boolean(busy) || !providerId || !skuName || gpuCount < 1 || gpuCount > maxGpu}
      onPress={() => void runEstimate()}>计算预计时间</Button>

    {estimate && <section className="ov-estimate" aria-label="预计完成时间" aria-live="polite">
      <strong>{estimate.estimatedSeconds} 秒</strong>
      <p>{estimate.jobCount} 个任务 · {estimate.gpuCount} 卡 · 单任务基准 {estimate.benchmarkSeconds} 秒</p>
      <p>预计完成：<time dateTime={estimate.estimatedCompletedAt}>{new Date(estimate.estimatedCompletedAt).toLocaleString('zh-CN', { hour12: false })}</time></p>
      <ul>{estimate.assumptions.map((line) => <li key={line}>{line}</li>)}</ul>
    </section>}

    {isLive && <label className="ov-check"><input type="checkbox" checked={paid} disabled={Boolean(busy)}
      onChange={(event) => setPaid(event.target.checked)} />我了解本次启动会产生智算云扉费用，确认付费派发。</label>}
    {!canWrite && <p role="status">当前为只读权限。</p>}
    <div className="ov-dialog-footer">
      <Button variant="secondary" isDisabled={Boolean(busy)} onPress={requestClose}>稍后派发</Button>
      <Button isPending={busy === 'start'} isDisabled={startDisabled} onPress={() => void runStart()}>确认启动</Button>
    </div>
  </dialog>;
}

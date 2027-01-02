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

function formatDuration(seconds: number) {
  if (!Number.isFinite(seconds) || seconds <= 0) return '—';
  const total = Math.max(1, Math.round(seconds));
  if (total < 60) return `约 ${total} 秒`;
  const minutes = Math.round(total / 60);
  if (minutes < 60) return `约 ${minutes} 分钟`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest === 0 ? `约 ${hours} 小时` : `约 ${hours} 小时 ${rest} 分钟`;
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
  const [skuName, setSkuName] = useState('');
  const [gpuCount, setGpuCount] = useState(1);
  const [estimate, setEstimate] = useState<Estimate>();
  const [estimateError, setEstimateError] = useState('');
  const [paid, setPaid] = useState(false);
  const [busy, setBusy] = useState<'estimate' | 'start' | false>(false);
  const skuPath = providerId && appliedArea
    ? `/v2/video-generation/providers/${encodeURIComponent(providerId)}/skus?areaName=${encodeURIComponent(appliedArea)}`
    : null;
  const skus = useRead(root, skuPath, 0, decodeSkus, 0);
  const providerRows = providers.data?.items.filter((item) => item.provider === 'aigate' && item.enabled) ?? [];
  const firstProviderId = providerRows[0]?.id ?? '';
  const firstProviderArea = providerRows[0]?.areaName ?? '';
  const skuRows = skus.loading ? [] : (skus.data?.items ?? []);
  const firstSkuName = skuRows[0]?.skuName ?? '';
  const selectedSku = skuRows.find((item) => item.skuName === skuName);
  const hasSelectedSku = Boolean(selectedSku);
  const maxGpu = Math.max(1, Math.min(8, selectedSku?.maxGpuCount ?? 8));
  const canEstimate = canWrite && Boolean(providerId) && Boolean(skuName) && hasSelectedSku
    && gpuCount >= 1 && gpuCount <= maxGpu;
  const isLive = batch.mode === 'live';

  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    if (!element.open) element.showModal();
    return () => { if (element.open) element.close(); };
  }, []);

  useEffect(() => {
    if (providerId || !firstProviderId) return;
    setProviderId(firstProviderId);
    setAreaDraft(firstProviderArea);
    setAppliedArea(firstProviderArea);
  }, [providerId, firstProviderId, firstProviderArea]);

  useEffect(() => {
    if (!skuName && firstSkuName) setSkuName(firstSkuName);
  }, [skuName, firstSkuName]);

  function invalidatePlan() {
    estimateSequence.current += 1;
    setEstimate(undefined);
    setPaid(false);
    setEstimateError('');
  }

  function chooseProvider(id: string) {
    if (id === providerId) return;
    const profile = providerRows.find((item) => item.id === id);
    const area = profile?.areaName ?? '';
    setProviderId(id);
    setAreaDraft(area);
    setAppliedArea(area);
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
    if (area === appliedArea) {
      if (skus.error) {
        invalidatePlan();
        setSkuName('');
        setGpuCount(1);
        skus.retry();
      }
      return;
    }
    invalidatePlan();
    setSkuName('');
    setGpuCount(1);
    setAppliedArea(area);
  }

  async function runEstimate() {
    if (!canWrite || estimating.current || starting.current || !providerId || !skuName
      || !hasSelectedSku || gpuCount < 1 || gpuCount > maxGpu) return;
    estimating.current = true;
    setBusy('estimate');
    const sequence = ++estimateSequence.current;
    const closePending = notify.pending('正在计算预计时间');
    try {
      const response = await command<unknown>(root, `/v2/video-generation/batches/${encodeURIComponent(batch.id)}/estimate`, 'POST', {
        providerProfileId: providerId, skuName, gpuCount,
      });
      if (sequence === estimateSequence.current) {
        setEstimate(decodeEstimate(response));
        setEstimateError('');
      }
    } catch (error) {
      if (sequence === estimateSequence.current) {
        const message = errorText(error);
        setEstimate(undefined);
        setEstimateError(message);
        notify.failure('预计时间计算失败', message);
      }
    } finally {
      closePending();
      estimating.current = false;
      setBusy(false);
    }
  }

  // 供应商、GPU 规格和卡数确定后自动估算；估算在途时改了输入会作废旧结果，等本次结束再按新输入重算
  useEffect(() => {
    if (!canEstimate || busy || estimate || estimateError) return;
    if (estimating.current || starting.current) return;
    void runEstimate();
  }, [canEstimate, busy, estimateError, providerId, skuName, gpuCount, hasSelectedSku, maxGpu]);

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
    <p>{batchStatusLabels[batch.status] ?? batch.status} · {batch.total} 个任务 · 换装视频生成（第 {batch.workflowVersion} 版）</p>
    <ReadToast loading={providers.loading} title="正在读取智算云扉配置" />
    <ReadToast title="供应商配置读取失败" error={providers.error} retry={providers.retry} blocked={providers.blocked} />
    <ReadToast loading={skus.loading} title="正在读取 GPU 规格" />
    <ReadToast title="GPU 规格读取失败" error={skus.error} retry={skus.retry} blocked={skus.blocked} />

    <div className="ov-dispatch-form">
      <label>供应商配置
        <select value={providerId} disabled={Boolean(busy)} onChange={(event) => chooseProvider(event.target.value)}>
          {!providerRows.length && <option value="">暂无已启用的智算云扉配置</option>}
          {providerRows.map((profile, index) => <option key={profile.id} value={profile.id}>{providerRows.length === 1 ? '智算云扉' : `智算云扉（配置 ${index + 1}）`}</option>)}
        </select>
      </label>
      <TextField value={areaDraft} onChange={(value) => { setAreaDraft(value); invalidatePlan(); }} isDisabled={Boolean(busy) || !providerId}>
        <Label>区域</Label><Input placeholder="供应商区域" />
      </TextField>
      <Button variant="secondary" isDisabled={Boolean(busy) || !providerId || !areaDraft.trim() || (areaDraft.trim() === appliedArea && !skus.error)} onPress={querySkus}>刷新可选规格</Button>
      <label>GPU 规格
        <select value={skuName} disabled={Boolean(busy) || !skuRows.length} onChange={(event) => { setSkuName(event.target.value); setGpuCount(1); invalidatePlan(); }}>
          {!skuRows.length && <option value="">{appliedArea ? '该区域没有可用规格' : '请先填写区域并刷新可选规格'}</option>}
          {skuRows.map((sku) => <option key={sku.skuName} value={sku.skuName}>{sku.skuName}</option>)}
        </select>
      </label>
      <TextField value={String(gpuCount)} onChange={(value) => { setGpuCount(Number(value)); invalidatePlan(); }} isDisabled={Boolean(busy) || !skuName}>
        <Label>GPU 卡数（最多 {maxGpu} 卡）</Label><Input type="number" min={1} max={maxGpu} step={1} />
      </TextField>
    </div>
    {selectedSku && <p className="ov-muted">规格 {selectedSku.vmSize ?? '—'} · 价格 {selectedSku.price ?? '—'}</p>}
    {!skus.loading && skus.data?.note && <p className="ov-muted ov-small">{skus.data.note}</p>}
    {busy === 'estimate' && <p className="ov-muted" role="status">正在计算预计时间…</p>}
    {!estimate && !busy && canEstimate && <Button variant="secondary" isDisabled={!canWrite}
      onPress={() => void runEstimate()}>重新计算预计时间</Button>}

    {estimate && <section className="ov-estimate" aria-label="预计完成时间" aria-live="polite">
      <strong>{formatDuration(estimate.estimatedSeconds)}</strong>
      <p>{estimate.jobCount} 个任务 · {estimate.gpuCount} 卡 · 单任务基准 {formatDuration(estimate.benchmarkSeconds)}</p>
      <p>预计完成：<time dateTime={estimate.estimatedCompletedAt}>{new Date(estimate.estimatedCompletedAt).toLocaleString('zh-CN', { hour12: false })}</time></p>
      <ul>{estimate.assumptions.map((line) => <li key={line}>{line}</li>)}</ul>
    </section>}

    {isLive && <label className="ov-check"><input type="checkbox" checked={paid} disabled={Boolean(busy) || !canWrite}
      onChange={(event) => setPaid(event.target.checked)} />我了解本次启动会产生智算云扉费用，确认付费派发。</label>}
    {!canWrite && <p role="status">当前账号为只读权限，不能计算预计时间或启动批次。</p>}
    <div className="ov-dialog-footer">
      <Button variant="secondary" isDisabled={Boolean(busy)} onPress={requestClose}>稍后派发</Button>
      <Button isPending={busy === 'start'} isDisabled={startDisabled} onPress={() => void runStart()}>确认启动</Button>
    </div>
  </dialog>;
}

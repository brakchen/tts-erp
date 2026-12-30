import { Button, Checkbox, Input, Label, ListBox, Modal, Select, TextField } from '@heroui/react';
import { useEffect, useRef, useState } from 'react';
import { useOperationToast } from '../../shared/operation-toast';
import { ReadToast } from '../../shared/read-toast';
import {
  BENCHMARK_DISCLAIMER,
  BENCHMARK_REFERENCE,
  SKU_STOCK_NOTE,
  assumptionLines,
  decodeProviders,
  decodeSkus,
  isPendingBatch,
  maxSelectableGpu,
  scalarText,
  statusLabels,
  type Batch,
  type Estimate,
} from './contracts';
import { errorText, estimateBatch, isUncertainWriteResult, listBatches, startBatch, useRead } from './requests';

function Choice({ label, value, options, onChange, disabled, placeholder = '请选择' }: {
  label: string;
  value: string;
  options: { id: string; name: string }[];
  onChange: (value: string) => void;
  disabled?: boolean;
  placeholder?: string;
}) {
  return (
    <Select isDisabled={disabled} selectedKey={value || null} placeholder={placeholder}
      onSelectionChange={(key) => onChange(String(key ?? ''))}>
      <Label>{label}</Label>
      <Select.Trigger className="min-h-11"><Select.Value /><Select.Indicator /></Select.Trigger>
      <Select.Popover>
        <ListBox>{options.map((option) => (
          <ListBox.Item key={option.id} id={option.id} textValue={option.name}>{option.name}</ListBox.Item>
        ))}</ListBox>
      </Select.Popover>
    </Select>
  );
}

function Check({ label, selected, onChange, disabled }: {
  label: string; selected: boolean; onChange: (checked: boolean) => void; disabled?: boolean;
}) {
  return (
    <Checkbox className="min-h-11" isDisabled={disabled} isSelected={selected} onChange={onChange}>
      <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control><Label>{label}</Label></Checkbox.Content>
    </Checkbox>
  );
}

export interface DispatchConfirmationProps {
  batch: Batch;
  root: string;
  canWrite: boolean;
  onClose: () => void;
  onRefresh: () => void;
  onStarted: (title: string, description?: string) => void;
}

export function DispatchConfirmation({ batch, root, canWrite, onClose, onRefresh, onStarted }: DispatchConfirmationProps) {
  const notify = useOperationToast();
  const isLive = batch.mode === 'live';
  const [providerProfileId, setProviderProfileId] = useState('');
  const [areaDraft, setAreaDraft] = useState('');
  const [appliedArea, setAppliedArea] = useState('');
  const [skuRevision, setSkuRevision] = useState(0);
  const [skuName, setSkuName] = useState('');
  const [gpuCount, setGpuCount] = useState('1');
  const [estimate, setEstimate] = useState<Estimate>();
  const [paid, setPaid] = useState(false);
  const [estimating, setEstimating] = useState(false);
  const [starting, setStarting] = useState(false);

  const estimatePending = useRef(false);
  const startPending = useRef(false);
  const estimateSeq = useRef(0);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const providers = useRead(root, '/v2/video-generation/providers', 0, decodeProviders);
  const skuPath = providerProfileId && appliedArea
    ? `/v2/video-generation/providers/${encodeURIComponent(providerProfileId)}/skus?areaName=${encodeURIComponent(appliedArea)}`
    : null;
  const skus = useRead(root, skuPath, skuRevision, decodeSkus);

  const providerRows = providers.data?.items ?? [];
  const enabledProviders = providerRows.filter((profile) => profile.enabled);
  const skuRows = skus.data?.items ?? [];
  const selectedSku = skuRows.find((sku) => sku.skuName === skuName);
  const gpuOptions = Array.from({ length: maxSelectableGpu(selectedSku) }, (_, index) => ({
    id: String(index + 1),
    name: `${index + 1} 卡`,
  }));
  const gpuValue = Number(gpuCount);
  const gpuValid = Number.isInteger(gpuValue) && gpuValue >= 1 && gpuValue <= maxSelectableGpu(selectedSku);
  const busy = estimating || starting;
  const startDisabled = !canWrite || busy || !providerProfileId || !skuName || !gpuValid || (isLive && !paid);

  function invalidatePlan() {
    estimateSeq.current += 1;
    setEstimate(undefined);
    setPaid(false);
  }

  function chooseProvider(id: string) {
    if (id === providerProfileId) return;
    const defaultArea = providerRows.find((profile) => profile.id === id)?.areaName ?? '';
    setProviderProfileId(id);
    setAreaDraft(defaultArea);
    setAppliedArea(defaultArea);
    setSkuName('');
    setGpuCount('1');
    invalidatePlan();
  }

  function chooseSku(value: string) {
    setSkuName(value);
    const next = skuRows.find((sku) => sku.skuName === value);
    if (gpuValue < 1 || gpuValue > maxSelectableGpu(next)) setGpuCount('1');
    invalidatePlan();
  }

  function chooseGpu(value: string) {
    setGpuCount(value);
    invalidatePlan();
  }

  function querySkus() {
    if (!providerProfileId || starting) return;
    const nextArea = areaDraft.trim();
    if (!nextArea) {
      notify.warning('请填写区域 areaName', '查询供应商 SKU 需要非空区域名称。');
      return;
    }
    invalidatePlan();
    setSkuName('');
    setGpuCount('1');
    setAppliedArea(nextArea);
    setSkuRevision((n) => n + 1);
  }

  async function runEstimate() {
    if (!canWrite || estimatePending.current || starting || !providerProfileId || !skuName || !gpuValid) return;
    estimatePending.current = true;
    setEstimating(true);
    const seq = ++estimateSeq.current;
    try {
      const result = await estimateBatch(root, batch.id, { providerProfileId, skuName, gpuCount: gpuValue });
      if (!mounted.current || seq !== estimateSeq.current) return;
      setEstimate(result);
    } catch (failure) {
      if (mounted.current && seq === estimateSeq.current) {
        setEstimate(undefined);
        notify.failure('预计时间计算失败', errorText(failure));
      }
    } finally {
      estimatePending.current = false;
      if (mounted.current) setEstimating(false);
    }
  }

  async function runStart() {
    if (startPending.current || startDisabled) return;
    startPending.current = true;
    setStarting(true);
    const input = { providerProfileId, skuName, gpuCount: gpuValue, confirmPaid: isLive ? paid : false };
    try {
      await startBatch(root, batch.id, input);
      if (!mounted.current) return;
      onRefresh();
      onStarted('批次已启动');
      return;
    } catch (failure) {
      if (!mounted.current) return;
      if (isUncertainWriteResult(failure)) {
        try {
          const fresh = await listBatches(root);
          if (!mounted.current) return;
          const current = fresh.items.find((item) => item.id === batch.id);
          onRefresh();
          if (current && !isPendingBatch(current)) {
            onStarted('已核实批次已启动', `原批次当前状态：${current.status}`);
            return;
          }
          notify.failure('启动结果未确认',
            `已重新读取原批次，当前状态为 ${current ? (statusLabels[current.status] ?? current.status) : '未找到'}。请核对后再操作，写操作不会自动重放。`,
            { uncertain: true });
        } catch {
          if (mounted.current) {
            onRefresh();
            notify.failure('启动结果未确认', '原批次状态读取失败，请先刷新核对后再操作，写操作不会自动重放。', { uncertain: true });
          }
        }
      } else {
        notify.failure('批次启动失败', errorText(failure));
      }
    } finally {
      startPending.current = false;
      if (mounted.current) setStarting(false);
    }
  }

  const lines = estimate ? assumptionLines(estimate.assumptions) : [];

  return (
    <Modal.Backdrop isOpen isDismissable={!busy} isKeyboardDismissDisabled={busy}
      onOpenChange={(open) => { if (!open && !busy) onClose(); }}>
      <Modal.Container size="lg" scroll="inside">
        <Modal.Dialog>
          {!busy && <Modal.CloseTrigger aria-label="关闭弹窗" className="min-h-11 min-w-11" />}
          <Modal.Header><Modal.Heading>确认批次派发</Modal.Heading></Modal.Header>
          <Modal.Body className="space-y-4">
            <div className="space-y-1 rounded-lg border p-3">
              <p className="break-all font-mono text-xs">{batch.id}</p>
              <p>工作流 {batch.workflowId} · 版本 {batch.workflowVersion} · {batch.total} 个任务</p>
              <p>模式 {batch.mode} · 状态 {statusLabels[batch.status] ?? batch.status}</p>
            </div>
            <p className="text-sm text-muted">{BENCHMARK_REFERENCE}{BENCHMARK_DISCLAIMER}</p>

            <ReadToast loading={providers.loading} title="正在读取供应商…" />
            <ReadToast title="供应商列表读取失败" error={providers.error} retry={providers.retry} blocked={providers.blocked} />
            <ReadToast loading={skus.loading} title="正在读取 SKU…" />
            <ReadToast title="SKU 列表读取失败" error={skus.error} retry={skus.retry} blocked={skus.blocked} />

            <form aria-label="派发配置" className="space-y-4"
              onSubmit={(event) => { event.preventDefault(); void runEstimate(); }}>
              <Choice label="供应商" value={providerProfileId} disabled={busy}
                placeholder="请选择已启用的供应商" onChange={chooseProvider}
                options={enabledProviders.map((profile) => ({ id: profile.id, name: `${profile.provider} · ${profile.id}` }))} />
              {providers.data && enabledProviders.length === 0 && <p role="status">暂无已启用的供应商配置。</p>}

              <div className="flex flex-wrap items-end gap-2">
                <div className="min-w-0 flex-1">
                  <TextField value={areaDraft} onChange={setAreaDraft} isDisabled={busy || !providerProfileId}>
                    <Label>区域 areaName</Label>
                    <Input fullWidth className="min-h-11" placeholder="填写区域，例如华东一区" />
                  </TextField>
                </div>
                <Button type="button" variant="secondary" className="min-h-11 min-w-11"
                  isDisabled={busy || !providerProfileId} onPress={querySkus}>查询 SKU</Button>
              </div>

              <Choice label="SKU" value={skuName} disabled={busy || !providerProfileId || !appliedArea || skus.loading}
                placeholder={!providerProfileId ? '请先选择供应商' : !appliedArea ? '请先填写区域并查询 SKU' : skus.loading ? '正在加载 SKU…' : '请选择 SKU'}
                onChange={chooseSku} options={skuRows.map((sku) => ({ id: sku.skuName, name: sku.skuName }))} />
              {providerProfileId && !appliedArea && <p role="status">请填写区域后点击“查询 SKU”。</p>}
              {skus.data && providerProfileId && appliedArea && !skus.error && skuRows.length === 0 && <p role="status">该供应商未返回可选 SKU。</p>}
              <p className="text-xs text-muted">{skus.data?.note ?? SKU_STOCK_NOTE}</p>

              {selectedSku && (
                <dl className="grid gap-2 rounded-lg border p-3 text-sm sm:grid-cols-2" aria-label="所选 SKU 规格">
                  <div><dt className="text-muted">规格型号</dt><dd>{scalarText(selectedSku.vmSize)}</dd></div>
                  <div><dt className="text-muted">CPU</dt><dd>{scalarText(selectedSku.cpuCore)}</dd></div>
                  <div><dt className="text-muted">内存</dt><dd>{scalarText(selectedSku.memorySize)}</dd></div>
                  <div><dt className="text-muted">系统盘</dt><dd>{scalarText(selectedSku.sysDiskSize)}</dd></div>
                  <div><dt className="text-muted">最大卡数</dt><dd>{selectedSku.maxGpuCount}</dd></div>
                  <div><dt className="text-muted">价格</dt><dd>{scalarText(selectedSku.price)}</dd></div>
                </dl>
              )}

              <Choice label="卡数（GPU）" value={skuName ? gpuCount : ''} disabled={busy || !skuName}
                placeholder="请先选择 SKU" onChange={chooseGpu} options={gpuOptions} />

              <Button type="submit" variant="secondary" className="min-h-11" aria-busy={estimating}
                isDisabled={!canWrite || busy || !providerProfileId || !skuName || !gpuValid}>
                计算预计时间
              </Button>
            </form>

            {estimate && (
              <section aria-label="预计完成时间" className="space-y-2 rounded-lg border bg-success-soft p-3" aria-live="polite">
                <h3 className="font-semibold">预计完成时间</h3>
                <dl className="grid gap-2 sm:grid-cols-2">
                  <div><dt>预计总耗时</dt><dd className="font-semibold">{estimate.estimatedSeconds} 秒</dd></div>
                  <div><dt>单任务基准</dt><dd>{estimate.benchmarkSeconds} 秒</dd></div>
                  <div><dt>任务数</dt><dd>{estimate.jobCount}</dd></div>
                  <div><dt>本次卡数</dt><dd>{estimate.gpuCount} 卡</dd></div>
                </dl>
                <p>预计完成：<time dateTime={estimate.estimatedCompletedAt} className="font-semibold">{estimate.estimatedCompletedAt}</time></p>
                <p className="text-sm">{BENCHMARK_DISCLAIMER}</p>
                {lines.length > 0 && <ul className="list-disc space-y-1 pl-5 text-sm">{lines.map((line) => <li key={line}>{line}</li>)}</ul>}
              </section>
            )}

            {isLive && (
              <div className="rounded-lg bg-warning-soft p-3">
                <Check label="我了解本次启动会产生供应商费用，确认付费派发。" selected={paid} onChange={setPaid} disabled={busy || !canWrite} />
              </div>
            )}
            {!canWrite && <p role="status">当前为只读权限。</p>}
          </Modal.Body>
          <Modal.Footer>
            <Button type="button" variant="secondary" className="min-h-11 min-w-11" isDisabled={starting} onPress={onClose}>取消</Button>
            <Button type="button" className="min-h-11 min-w-11" aria-busy={starting} isDisabled={startDisabled} onPress={() => { void runStart(); }}>
              确认启动
            </Button>
          </Modal.Footer>
        </Modal.Dialog>
      </Modal.Container>
    </Modal.Backdrop>
  );
}

export default DispatchConfirmation;

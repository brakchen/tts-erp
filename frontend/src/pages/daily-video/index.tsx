import { ReadCooldown, ReadToast } from '../../shared/read-toast';
import { NoticeToast } from '../../shared/notice-toast';
import { useEffect, useState } from 'react';
import { Button, Label, ListBox, Modal, Select, Table, buttonVariants } from '@heroui/react';
import PageIntro from '../../shared/PageIntro';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import DeviceControlDialog, { type DeviceControlTarget } from '../../shared/device-control/DeviceControlDialog';
import type { PageProps } from '../../shared/contracts';
import { pathFor } from '../../shared/api/paths';
import { useOperationToast } from '../../shared/operation-toast';
import { Inventory } from './Inventory';
import { useVideoRead } from './useVideoRead';
import { BatchFacts, Facts, HoldCard, Pagination, ReadError } from './Facts';
import { decodeBatch, decodeBatches, decodeHold, decodeHolds, decodeResources, decodeVideos, type Batch, type Hold } from './contracts';
import { useDailyCommand } from './useDailyCommand';
import { useDailyPage } from './useDailyPage';

const api = '/v2/daily-video';
const refreshKey = 'tts-erp.daily-video.refresh';
const filters = [['', '全部'], ['active', '尚未结束'], ['planned', '待发布'], ['publishing', '发布中'], ['paused', '已暂停'], ['complete', '全部完成']] as const;
const batchPath = (id: string) => `${api}/batches/${encodeURIComponent(id)}`;
const holdPath = (id: string) => `${api}/holds/${encodeURIComponent(id)}`;
function exactBatch(value: unknown, id: string): Batch { const row = decodeBatch(value); if (row.batchId !== id) throw new Error('批次身份不匹配'); return row; }

function BatchActions({ batch, canWrite, blocked, act }: { batch: Batch; canWrite: boolean; blocked: boolean; act: (batch: Batch, action: 'pause' | 'resume') => unknown }) {
  return <div className="flex flex-wrap gap-2">
    {batch.allowedActions.includes('pause') && <Button size="sm" variant="secondary" isDisabled={!canWrite || blocked} onPress={() => { void act(batch, 'pause'); }}>暂停此批次</Button>}
    {batch.allowedActions.includes('resume') && <Button size="sm" variant="secondary" isDisabled={!canWrite || blocked} onPress={() => { void act(batch, 'resume'); }}>继续此批次</Button>}
  </div>;
}
function exactHold(value: unknown, id: string): Hold { const row = decodeHold(value); if (row.incidentId !== id) throw new Error('待办身份不匹配'); return row; }

function DailyVideoContent({ bootstrap }: PageProps) {
  const root = bootstrap.rootPath;
  const canWrite = bootstrap.roleCapabilities?.readwrite === true;
  const [revision, setRevision] = useState(0);
  const [auto, setAuto] = useState(() => { try { return localStorage.getItem(refreshKey) !== 'off'; } catch { return true; } });
  const [visible, setVisible] = useState(() => !document.hidden);
  const [filter, setFilter] = useState('');
  const [selectedBatch, setSelectedBatch] = useState<string | null>(null);
  const [selectedHold, setSelectedHold] = useState<string | null>(() => new URLSearchParams(window.location.search).get('incidentId'));
  const [handoff, setHandoff] = useState<Hold>();
  const [control, setControl] = useState<{ target: DeviceControlTarget; title: string }>();
  const command = useDailyCommand(root);
  const notify = useOperationToast();
  const refresh = () => setRevision((value) => value + 1);
  useEffect(() => { const update = () => setVisible(!document.hidden); document.addEventListener('visibilitychange', update); return () => document.removeEventListener('visibilitychange', update); }, []);
  const batchQuery = filter ? `?${new URLSearchParams({ status: filter })}` : '';
  const batches = useDailyPage(root, `${api}/batches${batchQuery}`, decodeBatches, revision, auto, visible);
  const holds = useDailyPage(root, `${api}/holds?status=active`, decodeHolds, revision, auto, visible);
  const resources = useDailyPage(root, `${api}/resources`, decodeResources, revision, auto, visible);
  const detail = useVideoRead(root, selectedBatch ? batchPath(selectedBatch) : null, decodeBatch, revision, auto, visible);
  const holdDetail = useVideoRead(root, selectedHold ? holdPath(selectedHold) : null, decodeHold, revision, auto, visible);
  const videos = useDailyPage(root, selectedBatch ? `${batchPath(selectedBatch)}/videos` : null, decodeVideos, revision, auto, visible);
  const readBlocked = batches.blocked || holds.blocked || resources.blocked || detail.blocked || holdDetail.blocked || videos.blocked;

  useEffect(() => {
    if (command.failure) {
      notify.dismiss();
      notify.failure('操作未完成', command.failure.message, { uncertain: command.failure.needsCheck });
    }
  }, [command.failure, notify]);
  function toggleRefresh(value: string) {
    const enabled = value === 'on'; setAuto(enabled);
    try { localStorage.setItem(refreshKey, enabled ? 'on' : 'off'); } catch { /* Only an optional refresh preference is persisted. */ }
  }
  async function actBatch(batch: Batch, action: 'pause' | 'resume') {
    if (!canWrite || command.blocked || !batch.allowedActions.includes(action)) return;
    const result = await command.send(`${batchPath(batch.batchId)}/${action}`, { requestId: crypto.randomUUID(), expectedVersion: batch.rowVersion },
      (value) => exactBatch(value, batch.batchId), { kind: 'batch', id: batch.batchId, path: batchPath(batch.batchId), label: `${batch.businessDate} ${batch.storeLabels.join('、')}` });
    if (result) { notify.success(action === 'pause' ? '暂停请求已受理' : '继续请求已受理', '当前进展以更新后的批次状态为准。'); refresh(); }
  }
  async function actHold(hold: Hold, action: 'ack' | 'request_recheck') {
    if (!canWrite || command.blocked || !hold.allowedActions.includes(action)) return;
    const result = await command.send(`${holdPath(hold.incidentId)}/${action === 'request_recheck' ? 'request-recheck' : 'ack'}`,
      { requestId: crypto.randomUUID(), expectedVersion: hold.rowVersion, ...(action === 'request_recheck' ? { controlReturned: true } : {}) }, (value) => exactHold(value, hold.incidentId),
      { kind: 'hold', id: hold.incidentId, path: holdPath(hold.incidentId), label: `${hold.deviceLabel}人工待办` });
    if (result) {
      notify.success(action === 'ack' ? '已登记接手' : '检查请求已受理', action === 'ack' ? '设备继续等待人工处理。' : '等待执行者检查，尚未解除等待或恢复发布。');
      setHandoff(undefined); refresh();
    }
  }
  function chooseHoldAction(hold: Hold, action: 'ack' | 'request_recheck') {
    if (!canWrite || command.blocked) return;
    if (action === 'request_recheck') { setSelectedHold(null); setHandoff(hold); }
    else void actHold(hold, action);
  }
  async function checkFact() {
    const target = command.fact;
    if (!target) return;
    const result = await command.check((value) => target.kind === 'batch' ? exactBatch(value, target.id) : exactHold(value, target.id));
    if (result) {
      notify.dismiss();
      notify.success('已读取当前状态', '请根据当前状态和可用操作继续；原操作不会自动重试。');
      if (target.kind === 'batch') setSelectedBatch(target.id); else setSelectedHold(target.id);
      setHandoff(undefined); refresh();
    }
  }

  return <div className="erp-page">
    <PageIntro eyebrow="数据工具" title="每日视频发布" description="查看每日批次、处理手机验证码，跟进发布与设备收尾。" />
    <div className="flex flex-wrap items-end gap-3">
      <Select className="w-48" value={auto ? 'on' : 'off'} onChange={(key) => { if (typeof key === 'string') toggleRefresh(key); }}><Label>自动刷新</Label><Select.Trigger><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox><ListBox.Item id="on" textValue="开（每5秒）">开（每5秒）</ListBox.Item><ListBox.Item id="off" textValue="关">关</ListBox.Item></ListBox></Select.Popover></Select>
      <Button variant="secondary" isDisabled={readBlocked} onPress={refresh}>立即刷新</Button>
      <a className={buttonVariants({ variant: 'tertiary' })} href={pathFor(root, '/v2/pages/runtime-configs')}>通知与运行配置</a>
      <p className="text-sm text-muted">页面隐藏时暂停刷新。通知渠道在运行配置中管理。</p>
    </div>
    {readBlocked && <ReadCooldown message="读取暂时受限，请等待后再刷新。" />}
    {command.failure?.needsCheck && <section aria-label="核对原操作" className="erp-panel space-y-3"><p>{command.fact?.label}：查询当前状态后，再决定下一步。系统不会自动重新提交原操作。</p><Button isDisabled={command.pending || command.cooldown} onPress={() => { void checkFact(); }}>查询当前事实</Button></section>}
    {command.cooldown && <ReadCooldown message="操作暂时受限，等待结束后也不会自动重试。" />}

    <Inventory root={root} revision={revision} auto={auto} visible={visible}
      control={canWrite ? (serial) => setControl({target: {deviceSerial: serial}, title: serial + ' 远程操控'}) : undefined} />
    <section aria-label="需要人工处理" className="erp-panel space-y-4">
      <h2 className="text-xl font-semibold">需要人工处理</h2>
      <p>验证码必须在手机上由人完成。接手、请求检查和通知投递状态分别记录。</p>
      <ReadError name="人工待办" error={holds.error} />
      <ReadToast loading={holds.loading && !holds.background} title="正在读取人工待办…" />
      {holds.data && <>{holds.data.items.length === 0 && <p>当前没有需要人工处理的待办。</p>}
        <div className="grid min-w-0 gap-4 xl:grid-cols-2">{holds.data.items.map((hold) => <HoldCard key={hold.incidentId} hold={hold} disabled={!canWrite || command.blocked} onAction={chooseHoldAction} onDetail={(row) => setSelectedHold(row.incidentId)} onControl={canWrite ? (row) => setControl({ target: { incidentId: row.incidentId }, title: `${row.deviceLabel} 远程操控` }) : undefined} />)}</div>
        <Pagination name="人工待办" {...holds} />
      </>}
    </section>

    <section aria-label="每日批次" className="min-w-0 space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3"><h2 className="text-xl font-semibold">每日批次</h2>
        <Select className="w-48" value={`status:${filter}`} onChange={(key) => { if (typeof key === 'string') setFilter(key.slice(7)); }}><Label>批次状态</Label><Select.Trigger><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox>{filters.map(([value, label]) => <ListBox.Item key={value} id={`status:${value}`} textValue={label}>{label}</ListBox.Item>)}</ListBox></Select.Popover></Select>
      </div>
      <ReadError name="批次列表" error={batches.error} /><ReadToast loading={batches.loading && !batches.background} title="正在读取每日批次…" />
      {batches.data && <><p className="text-sm text-muted">最近核对：{batches.checkedAt ?? '—'}。统计来自完整计划，独立于下方视频明细的分页。</p>
        <VirtualizedTable variant="secondary" className="erp-table" aria-label="每日视频批次" contentClassName="min-w-[67rem] erp-table-content" scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': '每日批次表格滚动区域', tabIndex: 0 }}><Table.Header className="erp-table-head">
          {['业务日期 / 店铺', '当前状态', '计划 / 已提交', '平台确认', '提交待确认 / 结果未知', '音乐异常 / 待确认', '设备收尾', '操作'].map((label, i) => <Table.Column className="erp-table-column" key={label} isRowHeader={i === 0} minWidth={[204, 92, 116, 92, 164, 140, 112, 132][i]}>{label}</Table.Column>)}
        </Table.Header><Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">当前筛选下没有批次。</div>}>{batches.data.items.map((batch) => <Table.Row className="erp-table-row" key={batch.batchId} id={batch.batchId}>
          <Table.Cell className="erp-table-cell"><p>{batch.businessDate}</p><p>{batch.storeLabels.join('、')}</p></Table.Cell>
          <Table.Cell className="erp-table-cell"><p>{batch.statusLabel}</p><p className="text-sm text-muted">{batch.stageLabel}</p></Table.Cell>
          <Table.Cell className="erp-table-cell">{batch.counts.planned} / {batch.counts.submitted}</Table.Cell>
          <Table.Cell className="erp-table-cell">{batch.counts.publishedVerified}</Table.Cell>
          <Table.Cell className="erp-table-cell">{batch.counts.submittedUnconfirmed} / {batch.counts.unknown}</Table.Cell>
          <Table.Cell className="erp-table-cell">{batch.counts.musicExceptions} / {batch.counts.musicUnknown}</Table.Cell>
          <Table.Cell className="erp-table-cell">{batch.closeout.label}</Table.Cell>
          <Table.Cell className="erp-table-cell" focusMode="child"><div className="space-y-2"><Button size="sm" variant="secondary" aria-label={`查看批次 ${batch.batchId}`} onPress={() => setSelectedBatch(batch.batchId)}>查看详情</Button><BatchActions batch={batch} canWrite={canWrite} blocked={command.blocked} act={actBatch} /></div></Table.Cell>
        </Table.Row>)}</Table.Body></VirtualizedTable>
        <Pagination name="每日批次" {...batches} />
      </>}
    </section>

    <section aria-label="设备状态" className="erp-panel space-y-4"><h2 className="text-xl font-semibold">设备状态</h2><ReadError name="设备状态" error={resources.error} />
      <ReadToast loading={resources.loading && !resources.background} title="正在读取设备状态…" />
      {resources.data && <>{resources.data.items.length === 0 && <p>暂无设备记录。</p>}<div className="grid max-h-[70vh] min-w-0 gap-4 overflow-y-auto pr-1 md:grid-cols-2 xl:grid-cols-3">{resources.data.items.map((resource) => <article key={resource.resourceId} className="space-y-3 rounded-lg border border-default p-4"><h3 className="font-semibold">{resource.label}</h3><Facts items={[
        ['设备标识', resource.deviceSerialMasked], ['状态', resource.statusLabel], ['当前任务', resource.activeTaskLabel], ['暂停或等待原因', resource.pauseReason], ['设备收尾', resource.closeoutStatusLabel], ['最近心跳', resource.lastHeartbeatAt], ['执行者最近在线', resource.lastExecutorSeenAt],
      ]} />{canWrite && <Button size="sm" variant="secondary" onPress={() => setControl({ target: { resourceId: resource.resourceId }, title: `${resource.label} 远程操控` })}>远程操控</Button>}</article>)}</div><Pagination name="设备" {...resources} /></>}
    </section>

    <Modal.Backdrop isOpen={selectedBatch !== null} onOpenChange={(open) => { if (!open) setSelectedBatch(null); }}><Modal.Container size="lg" scroll="inside"><Modal.Dialog>
      <Modal.CloseTrigger aria-label="关闭批次详情" /><Modal.Header><Modal.Heading>批次详情</Modal.Heading></Modal.Header><Modal.Body className="space-y-5">
        <ReadError name="批次详情" error={detail.error} /><ReadToast loading={detail.loading && !detail.background} title="正在读取批次…" />
        <NoticeToast source="daily-batch-identity" title={detail.data && detail.data.batchId !== selectedBatch ? '批次身份不匹配，请重新查询。' : ''} tone="danger" timeout={0} />
        {detail.data && detail.data.batchId === selectedBatch && <><BatchFacts batch={detail.data} /><BatchActions batch={detail.data} canWrite={canWrite} blocked={command.blocked} act={actBatch} />
          <p className="text-sm">暂停仅针对这个批次，已在途动作仍需完成取证；设备上的手工任务不会因此被强制停止。</p></>}
        <section aria-label="视频明细" className="space-y-3"><h3 className="text-lg font-semibold">视频明细</h3><ReadError name="视频明细" error={videos.error} />
          <ReadToast loading={videos.loading && !videos.background} title="正在读取视频明细…" />
          {videos.data && <><VirtualizedTable variant="secondary" className="erp-table" aria-label="批次视频明细" maxHeight="min(50vh, 420px)" contentClassName="min-w-[68rem] erp-table-content" scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': '视频明细滚动区域', tabIndex: 0 }}><Table.Header className="erp-table-head">
            {['视频 / 商品', '设备 / 账号', '执行进展', '提交', '平台确认', '音乐', '待处理原因 / 最近证据'].map((label, i) => <Table.Column className="erp-table-column" key={label} isRowHeader={i === 0} minWidth={[244, 140, 120, 96, 96, 96, 200][i]}>{label}</Table.Column>)}
          </Table.Header><Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">此批次暂无视频明细。</div>}>{videos.data.items.map((video) => <Table.Row className="erp-table-row" key={video.videoId} id={video.videoId}>
            <Table.Cell className="erp-table-cell"><p className="max-w-52 break-all">{video.filename}</p><p>{video.productId}</p></Table.Cell><Table.Cell className="erp-table-cell"><p>{video.deviceLabel}</p></Table.Cell>
            <Table.Cell className="erp-table-cell">{video.stageLabel}</Table.Cell><Table.Cell className="erp-table-cell">{video.submissionStatusLabel}</Table.Cell><Table.Cell className="erp-table-cell">{video.platformStatusLabel}</Table.Cell><Table.Cell className="erp-table-cell">{video.musicStatusLabel}</Table.Cell><Table.Cell className="erp-table-cell"><p>{video.reasonLabel ?? '—'}</p><p>{video.lastEvidenceAt ?? '—'}</p></Table.Cell>
          </Table.Row>)}</Table.Body></VirtualizedTable><Pagination name="视频明细" {...videos} /></>}
        </section>
      </Modal.Body></Modal.Dialog></Modal.Container></Modal.Backdrop>

    <Modal.Backdrop isOpen={selectedHold !== null} onOpenChange={(open) => { if (!open) setSelectedHold(null); }}><Modal.Container size="lg" scroll="inside"><Modal.Dialog>
      <Modal.CloseTrigger aria-label="关闭人工待办" /><Modal.Header><Modal.Heading>人工待办详情</Modal.Heading></Modal.Header><Modal.Body className="space-y-4"><ReadError name="人工待办详情" error={holdDetail.error} />
        <ReadToast loading={holdDetail.loading && !holdDetail.background} title="正在读取人工待办…" />
        <NoticeToast source="daily-hold-identity" title={holdDetail.data && holdDetail.data.incidentId !== selectedHold ? '待办身份不匹配，请重新查询。' : ''} tone="danger" timeout={0} />
        {holdDetail.data && holdDetail.data.incidentId === selectedHold && <HoldCard hold={holdDetail.data} disabled={!canWrite || command.blocked} onAction={chooseHoldAction} onDetail={() => refresh()} onControl={canWrite ? (row) => setControl({ target: { incidentId: row.incidentId }, title: `${row.deviceLabel} 远程操控` }) : undefined} />}
      </Modal.Body></Modal.Dialog></Modal.Container></Modal.Backdrop>

    <Modal.Backdrop isOpen={handoff !== undefined} onOpenChange={(open) => { if (!open && !command.pending) setHandoff(undefined); }}><Modal.Container size="sm"><Modal.Dialog>
      <Modal.Header><Modal.Heading>交还手机控制权</Modal.Heading></Modal.Header><Modal.Body className="space-y-3"><p>{handoff?.deviceLabel}：请确认已在手机完成操作，并停止手动操作手机。</p><p>提交后仅请求检查。检查通过前设备仍保持等待；没有执行者在线时需等下一次执行者检查。</p>
        <NoticeToast source="daily-handoff" title={command.failure?.needsCheck ? '本次请求结果待核对' : ''}
          description="关闭此窗口后，使用页面“查询当前事实”，不要重复提交。" tone="warning" timeout={0} />
      </Modal.Body><Modal.Footer><Button variant="secondary" isDisabled={command.pending} onPress={() => setHandoff(undefined)}>暂不交还</Button><Button isDisabled={command.blocked || !canWrite} onPress={() => { if (handoff) void actHold(handoff, 'request_recheck'); }}>确认交还并请求检查</Button></Modal.Footer>
    </Modal.Dialog></Modal.Container></Modal.Backdrop>
    <DeviceControlDialog rootPath={root} open={control !== undefined} target={control?.target} title={control?.title} onClose={() => setControl(undefined)} />
  </div>;
}

export default function DailyVideo(props: PageProps) { return <DailyVideoContent key={props.bootstrap.rootPath} {...props} />; }

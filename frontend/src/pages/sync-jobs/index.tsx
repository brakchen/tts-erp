import { ReadCooldown, ReadToast, useLoadingToast } from '../../shared/read-toast';
import { NoticeToast } from '../../shared/notice-toast';
import { displayShopName } from '../../shared/shop-name';
import PageIntro from '../../shared/PageIntro';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import { useEffect, useRef, useState } from 'react';
import { Button, Label, ListBox, Modal, Select, Table } from '@heroui/react';
import { ApiError, requestJson, scheduleReadDelay } from '../../shared/api/client';
import { commandFailure, type CommandFailure } from '../../shared/api/command-errors';
import type { PageProps } from '../../shared/contracts';
import { useOperationToast } from '../../shared/operation-toast';
import { RunHistory, sources, states } from './RunHistory';
import { decodeAcknowledgement, decodeJobs, type Attempt, type Job, type JobsData } from './contracts';

type Recovery = { attempt: Attempt; phase: 'waiting' | 'checking' | 'checked' | 'failed' };
const listPath = '/v2/sync/jobs';
const displayTime = (value: string | null) => value === null ? '—' : new Date(value).toLocaleString('zh-CN', { hour12: false });

export default function SyncJobs({ bootstrap }: PageProps) {
  const canRead = bootstrap.roleCapabilities?.readwrite === true || bootstrap.roleCapabilities?.admin === true;
  const canAdmin = bootstrap.roleCapabilities?.readwrite === true;
  const [query,setQuery] = useState('');
  const [source,setSource] = useState('');
  const [status,setStatus] = useState('');
  const [exceptions,setExceptions] = useState(false);
  const [data, setData] = useState<JobsData>();
  const [loading, setLoading] = useState(false);
  const [readError, setReadError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [selection, setSelection] = useState<Record<string, string>>({});
  const [scopeReset, setScopeReset] = useState(false);
  const [history, setHistory] = useState<string>();
  const [confirmation, setConfirmation] = useState<Attempt>();
  const [pending, setPending] = useState(false);
  const [cooldown, setCooldown] = useState(false);
  const [denied, setDenied] = useState(false);
  const [failure, setFailure] = useState<CommandFailure>();
  const [recovery, setRecovery] = useState<Recovery>();
  const notify = useOperationToast();
  useLoadingToast(pending, '正在提交任务操作…');
  const mounted = useRef(true);
  const busy = useRef(false);
  const reading = useRef(false);
  const gate = useRef<Recovery | undefined>(undefined);
  const notBefore = useRef(0);
  const stopDelay = useRef<(() => void) | undefined>(undefined);
  const verification = useRef<AbortController | undefined>(undefined);
  const authorized = useRef({ canRead, canAdmin });
  authorized.current = { canRead, canAdmin };

  function wait(seconds: number) {
    if (!(seconds > 0)) return;
    notBefore.current = Math.max(notBefore.current, performance.now() + seconds * 1000);
    stopDelay.current?.(); setCooldown(true);
    stopDelay.current = scheduleReadDelay(() => { if (mounted.current) setCooldown(false); }, notBefore.current - performance.now());
  }
  function acceptSnapshot(snapshot: JobsData) {
    const availableShops = new Set(snapshot.tiktok_shops.map((shop) => shop.shop_id));
    const nextSelection = { ...selection };
    let removedSelection = false;
    for (const [jobName, shopId] of Object.entries(nextSelection)) {
      if (shopId && !availableShops.has(shopId)) {
        nextSelection[jobName] = ''; removedSelection = true;
      }
    }
    setSelection(nextSelection);
    if (removedSelection) setScopeReset(true);
    setData(snapshot); setReadError('');
  }
  function invalidateVerification() {
    const previous = gate.current;
    if (previous?.phase !== 'checked' && previous?.phase !== 'checking') return;
    verification.current?.abort();
    const waiting: Recovery = { ...previous, phase: 'waiting' };
    gate.current = waiting; setRecovery(waiting);
  }
  // 这三个函数每次渲染都会重建，直接写进依赖数组会让下面的拉取 effect 每渲染一次就重发一次请求；用 ref 持住最新闭包，行为与原来一致。
  const waitRef = useRef(wait);
  const acceptSnapshotRef = useRef(acceptSnapshot);
  const invalidateVerificationRef = useRef(invalidateVerification);
  waitRef.current = wait;
  acceptSnapshotRef.current = acceptSnapshot;
  invalidateVerificationRef.current = invalidateVerification;
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; stopDelay.current?.(); verification.current?.abort(); }; }, []);
  // biome-ignore lint/correctness/useExhaustiveDependencies: refresh 是手动刷新计数器（刷新任务按钮、提交成功、关闭批次记录都会 +1），它变化时必须重新拉取任务列表。
  useEffect(() => {
    if (!canRead || performance.now() < notBefore.current) return;
    const controller = new AbortController(); let current = true;
    invalidateVerificationRef.current();
    reading.current = true; setLoading(true); setReadError('');
    requestJson<unknown>(bootstrap.rootPath, listPath, { signal: controller.signal }).then(({ data: value }) => {
      const decoded = decodeJobs(value);
      if (current) acceptSnapshotRef.current(decoded);
    }).catch((error: unknown) => {
      if (!current) return;
      if (error instanceof ApiError) waitRef.current(error.retryAfter ?? 0);
      setData(undefined); setReadError(error instanceof ApiError ? `任务列表不可用（HTTP ${error.status}）` : '任务列表不可用，请明确刷新重试');
    }).finally(() => { if (current) { reading.current = false; setLoading(false); } });
    return () => { current = false; controller.abort(); reading.current = false; };
  }, [bootstrap.rootPath, canRead, refresh]);

  const blocked = !canRead || pending || loading || cooldown || denied || recovery !== undefined;
  const active = data?.jobs.some(j => ['queued','running'].includes(j.latest_run?.status ?? ''));
  useEffect(() => {
    if (!active || blocked || confirmation) return;
    const refreshVisible = () => {
      if (document.visibilityState === 'visible' && !busy.current && !reading.current) setRefresh(r => r + 1);
    };
    const timer = window.setInterval(refreshVisible, 10000);
    document.addEventListener('visibilitychange', refreshVisible);
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', refreshVisible); };
  }, [active, blocked, confirmation]);

  const visibleJobs = data?.jobs.filter(j => {
    const run = j.latest_run;
    return (!exceptions || j.is_exception === true) && (!source || run?.source === source) &&
      (!status || run?.status === status) && j.job_name.toLowerCase().includes(query.trim().toLowerCase());
  });
  function maySubmit(attempt: Attempt, checkedRecovery?: Recovery) {
    const gateAllows = checkedRecovery === undefined ? gate.current === undefined
      : gate.current === checkedRecovery && checkedRecovery.phase === 'checked' && checkedRecovery.attempt === attempt;
    return authorized.current.canRead && (attempt.kind !== 'enabled' || authorized.current.canAdmin)
      && !busy.current && !reading.current && !denied && performance.now() >= notBefore.current && gateAllows;
  }
  async function submit(attempt: Attempt, checkedRecovery?: Recovery) {
    if (!maySubmit(attempt, checkedRecovery)) return;
    busy.current = true;
    // Consume the captured recovery only after this submission owns the flight guard.
    if (checkedRecovery) { gate.current = undefined; setRecovery(undefined); }
    setPending(true); setFailure(undefined);
    try {
      const body = attempt.kind === 'enabled' ? { enabled: attempt.enabled } : attempt.shop_id === null ? {} : { shop_id: attempt.shop_id };
      const { data: value } = await requestJson<unknown>(bootstrap.rootPath, `/v2/admin/sync-jobs/${encodeURIComponent(attempt.job_name)}/${attempt.kind}`, {
        method: attempt.kind === 'enabled' ? 'PATCH' : 'POST', body: JSON.stringify(body),
      });
      const runId = decodeAcknowledgement(value, attempt);
      if (!mounted.current) return;
      if (attempt.kind === 'enabled') {
        setData((previous) => previous && { ...previous, jobs: previous.jobs.map((j) => j.job_name === attempt.job_name ? { ...j, enabled: attempt.enabled } : j) });
        notify.success('周期调度变更已确认');
      } else if (runId) {
        notify.success('已提交批次 #' + runId);
        setRefresh(r => r + 1);
      } else notify.warning('已提交后台', '尚未确认完成；请稍后明确刷新查看运行状态。');
    } catch (error: unknown) {
      if (!mounted.current) return;
      const result = commandFailure(error, { enabled: '周期调度', shop_id: '执行店铺' });
      setFailure(result); wait(result.retryAfter);
      if (error instanceof ApiError && [401, 403].includes(error.status)) setDenied(true);
      if (error instanceof ApiError && error.status === 409 && !result.retryAfter) {
        setRefresh(r => r + 1);
        return;
      }
      if (result.uncertain || (error instanceof ApiError && [404, 409].includes(error.status))) {
        const next: Recovery = { attempt, phase: 'waiting' }; gate.current = next; setRecovery(next);
      }
    } finally { busy.current = false; if (mounted.current) setPending(false); }
  }
  function trigger(job: Job) {
    const attempt: Attempt = { kind: 'trigger', job_name: job.job_name, shop_id: job.is_tiktok ? selection[job.job_name] || null : null };
    if (!maySubmit(attempt)) return;
    if (job.is_tiktok && attempt.shop_id === null) setConfirmation(attempt);
    else void submit(attempt);
  }
  async function verify() {
    const previous = gate.current;
    if (!previous || previous.phase === 'checking' || reading.current || busy.current || !canRead || performance.now() < notBefore.current) return;
    const next: Recovery = { ...previous, phase: 'checking' }; gate.current = next; setRecovery(next);
    const controller = new AbortController(); verification.current = controller;
    try {
      const { data: value } = await requestJson<unknown>(bootstrap.rootPath, listPath, { signal: controller.signal });
      if (!mounted.current || controller.signal.aborted || gate.current !== next) return;
      const decoded = decodeJobs(value);
      const attempt = previous.attempt;
      const job = decoded.jobs.find((j) => j.job_name === attempt.job_name);
      if (!job || (attempt.kind === 'trigger' && attempt.shop_id !== null
        && (!job.is_tiktok || !decoded.tiktok_shops.some((s) => s.shop_id === attempt.shop_id)))) throw new Error('核对未完成');
      if (mounted.current) { acceptSnapshot(decoded); const checked: Recovery = { ...previous, phase: 'checked' }; gate.current = checked; setRecovery(checked); }
    } catch (error: unknown) {
      if (!mounted.current || controller.signal.aborted) return;
      if (error instanceof ApiError) wait(error.retryAfter ?? 0);
      const failed: Recovery = { ...previous, phase: 'failed' }; gate.current = failed; setRecovery(failed);
    } finally { if (verification.current === controller) verification.current = undefined; }
  }
  function retry() {
    const previous = gate.current;
    if (previous?.phase !== 'checked') return;
    void submit(previous.attempt, previous);
  }
  function refreshJobs() {
    if (!canRead || reading.current || busy.current || gate.current?.phase === 'checking' || performance.now() < notBefore.current) return;
    // Reserve the read synchronously so a same-turn retry cannot consume recovery.
    reading.current = true; setLoading(true); invalidateVerification();
    setRefresh((n) => n + 1);
  }

  return <div className="erp-page">
    <PageIntro eyebrow="基础设置" title="定时任务" description="查看同步任务、执行记录与周期调度，按需手动触发。" />
    <div className="erp-toolbar"><h2 className="text-xl font-semibold">任务清单</h2>
      <Button variant="secondary" isDisabled={!canRead || loading || pending || cooldown || recovery?.phase === 'checking'} onPress={refreshJobs}>刷新任务</Button></div>
    <p>立即执行和启停周期调度均需要 readwrite 权限。停用周期调度不影响立即执行，权限以服务端判定为准。</p>
    {!canRead && <p role="alert">需要 readwrite 或 admin 才能读取任务管理数据。</p>}
    <ReadToast loading={loading} title="加载任务中…" /><ReadToast title="读取失败" error={readError} />
    <NoticeToast source="sync-scope-reset" title={scopeReset ? '原执行店铺已不可用，已重置为全部授权店铺' : ''}
      description="请重新选择执行店铺，或通过全店铺确认明确执行。" tone="warning" timeout={0} />
    <NoticeToast source="sync-submit-failure" title={failure ? '提交未完成' : ''}
      description={failure ? [failure.message, ...Object.values(failure.fieldErrors)].filter(Boolean).join('；') : ''}
      tone="danger" timeout={failure?.uncertain ? 0 : 6000} />
    {cooldown && <ReadCooldown message="服务端指定冷却中，读取和提交均暂停；到期不会自动重试。" />}
    {recovery && <section aria-label="命令核对" className="erp-panel space-y-2">
      <p className="break-all">原操作：{recovery.attempt.job_name} · {recovery.attempt.kind === 'enabled' ? (recovery.attempt.enabled ? '启用' : '停用') : `执行 / ${recovery.attempt.shop_id ?? '全部店铺或系统级'}`}</p>
      <Button isDisabled={cooldown || loading || recovery.phase === 'checking' || !canRead} onPress={() => { void verify(); }}>查询核对</Button>
      <ReadToast loading={recovery.phase === 'checking'} title="核对中…" />
      <NoticeToast source="sync-recovery" title={recovery.phase === 'failed' ? '核对未完成，请明确重试查询。'
        : recovery.phase === 'checked' ? '已读取当前公开任务状态' : ''}
        description={recovery.phase === 'checked' ? '不能证明原命令是否生效。重新执行可能重复上游同步，请明确决定。' : ''}
        tone={recovery.phase === 'failed' ? 'danger' : 'default'} timeout={0} />
      {recovery.phase === 'checked' && <Button isDisabled={loading || pending || cooldown || denied || !canRead || (recovery.attempt.kind === 'enabled' && !canAdmin)} onPress={retry}>核对后明确重试原操作</Button>}
    </section>}
    {canRead && data && <><p>服务端时间：{displayTime(data.server_time)}。健康级别与落后周期均沿用服务端结果；列表保持服务端顺序。</p>
      <div className="my-3 flex flex-wrap items-center gap-3">
        <input className="min-w-0 rounded-lg border border-separator p-2" type="search" aria-label="搜索任务" placeholder="搜索任务名" value={query} onChange={e=>setQuery(e.target.value)} />
        <select className="rounded-lg border border-separator p-2" aria-label="批次来源" value={source} onChange={e=>setSource(e.target.value)}>
          <option value="">全部来源</option>{Object.entries(sources).map(([k,v])=><option key={k} value={k}>{v}</option>)}
        </select>
        <select className="rounded-lg border border-separator p-2" aria-label="批次状态" value={status} onChange={e=>setStatus(e.target.value)}>
          <option value="">全部状态</option>{Object.entries(states).map(([k,v])=><option key={k} value={k}>{v}</option>)}
        </select>
        <label><input type="checkbox" checked={exceptions} onChange={e=>setExceptions(e.target.checked)} /> 只看异常</label>
      </div>
      <VirtualizedTable variant="secondary" className="erp-table" aria-label="定时任务" contentClassName="min-w-[93rem] erp-table-content" scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': '任务表格', tabIndex: 0 }}>
        <Table.Header className="erp-table-head">
        <Table.Column className="erp-table-column" isRowHeader minWidth={248}>任务</Table.Column><Table.Column className="erp-table-column" minWidth={100}>周期</Table.Column><Table.Column className="erp-table-column" minWidth={88}>范围</Table.Column><Table.Column className="erp-table-column" minWidth={136}>当前批次</Table.Column><Table.Column className="erp-table-column" minWidth={272}>状态</Table.Column><Table.Column className="erp-table-column" minWidth={220}>上次运行</Table.Column><Table.Column className="erp-table-column" minWidth={112}>周期调度</Table.Column><Table.Column className="erp-table-column" minWidth={296}>立即执行</Table.Column>
      </Table.Header><Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">{data.jobs.length ? '没有匹配的任务' : '暂无注册任务'}</div>}>{visibleJobs?.map((job) => <Table.Row className="erp-table-row" key={job.job_name} id={job.job_name}>
        <Table.Cell className="erp-table-cell"><div className="w-52 break-all"><p className="font-semibold">{job.job_name}</p><p>{job.module_path} · {job.entrypoint}</p>
          {job.queued === true && <Button size="sm" variant="secondary" isDisabled={blocked} aria-label={`查看批次 ${job.job_name}`} onPress={() => setHistory(job.job_name)}>批次记录</Button>}</div></Table.Cell>
        <Table.Cell className="erp-table-cell">{job.interval_seconds} 秒</Table.Cell><Table.Cell className="erp-table-cell"><p>{job.is_tiktok ? 'TikTok 店铺' : '系统级'}</p><p>{job.scope_type}</p></Table.Cell>
        <Table.Cell className="erp-table-cell">{job.latest_run ? <><p>#{job.latest_run.run_id} · {states[job.latest_run.status]}</p><p>{sources[job.latest_run.source]}</p></> : '暂无批次'}</Table.Cell>
        <Table.Cell className="erp-table-cell"><p>{job.last_status.severity}</p><p>{job.last_status.last_status ?? '从未运行'}</p><p>落后周期：{job.last_status.cycles_late ?? '—'}</p><p>间隔秒数：{job.last_status.lag_seconds ?? '—'}</p>{job.last_status.last_error !== null && <p>存在运行错误；详情暂不公开</p>}</Table.Cell>
        <Table.Cell className="erp-table-cell"><p>开始：{displayTime(job.last_status.last_run_at)}</p><p>结束：{displayTime(job.last_status.last_finished_at)}</p><p>下次预计：{!job.enabled ? '已暂停' : '待调度'}</p></Table.Cell>
        <Table.Cell className="erp-table-cell" focusMode="child"><p>{job.enabled ? '已启用' : '已停用'}</p><Button className="erp-table-action" variant="secondary" size="sm" isDisabled={blocked || !canAdmin} aria-label={`${job.enabled ? '停用' : '启用'} ${job.job_name} 周期调度`} onPress={() => { void submit({ kind: 'enabled', job_name: job.job_name, enabled: !job.enabled }); }}>{job.enabled ? '暂停定时' : '启用定时'}</Button></Table.Cell>
        <Table.Cell className="erp-table-cell" focusMode="child"><div className="w-64 space-y-2">{job.is_tiktok && <Select aria-label={`执行店铺 ${job.job_name}`} value={selection[job.job_name] || 'all'} isDisabled={blocked} onChange={(key) => {
          if (typeof key === 'string') { setSelection((s) => ({ ...s, [job.job_name]: key === 'all' ? '' : key })); setScopeReset(false); setFailure((f) => f && Object.keys(f.fieldErrors).length ? { ...f, fieldErrors: {} } : f); }
        }}><Label>执行店铺</Label><Select.Trigger aria-label={`执行店铺 ${job.job_name}`}><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox><ListBox.Item id="all" textValue="全部授权店铺">全部授权店铺</ListBox.Item>{data.tiktok_shops.map((s) => <ListBox.Item key={s.shop_id} id={s.shop_id} textValue={`${displayShopName(s, '未命名')} · ${s.shop_id}`}>{displayShopName(s, '未命名')} · {s.shop_id}{s.status === null ? '' : ` · ${s.status}`}</ListBox.Item>)}</ListBox></Select.Popover></Select>}
        <Button className="erp-table-action" variant="secondary" size="sm" isDisabled={blocked || (job.queued && job.is_tiktok && !data.tiktok_shops.length) || ['queued','running','needs_review'].includes(job.latest_run?.status ?? '')} aria-label={`执行 ${job.job_name}`} onPress={() => trigger(job)}>立即执行</Button>{job.is_tiktok && !data.tiktok_shops.length && <p>暂无授权店铺</p>}</div></Table.Cell>
      </Table.Row>)}</Table.Body></VirtualizedTable></>}
    {canRead && history && <RunHistory key={history} name={history} root={bootstrap.rootPath} close={() => { setHistory(undefined); setRefresh(n => n + 1); }} />}
    <Modal.Backdrop isOpen={confirmation !== undefined} onOpenChange={(open) => { if (!open) setConfirmation(undefined); }}><Modal.Container><Modal.Dialog>
      <Modal.Header><Modal.Heading>确认全店铺执行</Modal.Heading></Modal.Header><Modal.Body><p className="break-all">将立即执行 {confirmation?.job_name} 的全部授权店铺，可能触发多店铺上游同步，确定继续吗？</p></Modal.Body>
      <Modal.Footer><Button variant="secondary" onPress={() => setConfirmation(undefined)}>取消</Button><Button isDisabled={blocked} onPress={() => { const attempt = confirmation; setConfirmation(undefined); if (attempt) void submit(attempt); }}>确认全店铺执行</Button></Modal.Footer>
    </Modal.Dialog></Modal.Container></Modal.Backdrop>
  </div>;
}

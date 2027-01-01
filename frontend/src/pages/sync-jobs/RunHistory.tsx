import { ReadToast } from '../../shared/read-toast';
import { Button, Input, Label, Modal, TextField } from '@heroui/react';
import { useEffect, useRef, useState } from 'react';
import { ApiError, requestJson } from '../../shared/api/client';

type Run = {
  run_id: number; source: string; status: string; actions: string[];
  queued_at: string; started_at: string | null; finished_at: string | null;
  target_count: number; successes: number; failures: number;
};
type Page = { items: Run[]; next_cursor: number | null };
type RecoveryAction = 'review' | 'resolve' | 'replay';
type Detail = Run & {
  reviews?: { action:string; created_at:string }[];
  recovery_action: RecoveryAction | null; claim_id: string | null; worker_instance: string | null;
  heartbeat_at: string | null; progress_at: string | null; progress: string | null;
  child_pid: number | null; replay_of: number | null;
  targets: { target: string; attempts: {
  attempt: number; status: string; display_status?: string; rows_total: number; rows_inserted: number; rows_failed: number; reason: string | null;
}[] }[] };
export const states: Record<string, string> = {
  queued: '排队中', running: '执行中', succeeded: '成功', partial: '部分失败',
  failed: '失败', skipped: '已跳过', needs_review: '待核查', cancelled: '已取消',
};
export const sources: Record<string, string> = { scheduled: '定时', manual: '手动', cli: '命令行', replay: '人工补跑' };
const time = (value: string | null) => value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—';

function duration(start:string|null, end:string|null) {
  if (!start) return '—';
  const seconds = Math.floor((Date.parse(end ?? new Date().toISOString()) - Date.parse(start))/1000);
  return Number.isFinite(seconds) && seconds >= 0 ? seconds + ' 秒' : '—';
}

export function RunHistory({ root, name, close }: { root: string; name: string; close: () => void }) {
  const base = `/v2/admin/sync-jobs/${encodeURIComponent(name)}/runs`;
  const [cursor, setCursor] = useState<number>();
  const [id, setId] = useState<number>();
  const [refresh, setRefresh] = useState(0);
  const [page, setPage] = useState<Page>();
  const [detail, setDetail] = useState<Detail>();
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const busy = useRef(false);
  // biome-ignore lint/correctness/useExhaustiveDependencies: refresh 是刷新批次计数，变化时需要重新读取批次记录，函数体内不引用它
  useEffect(() => {
    const controller = new AbortController();
    setError(''); setReason(''); setPage(undefined); setDetail(undefined);
    const path = id ? '/' + id : cursor ? '?cursor=' + cursor : '';
    requestJson<Page | Detail>(root, base + path, { signal: controller.signal }).then(({ data }) => {
      if (controller.signal.aborted) return;
      if (id && 'targets' in data && data.run_id === id && Array.isArray(data.targets) && Array.isArray(data.actions)) setDetail(data);
      else if (!id && 'items' in data && Array.isArray(data.items)) setPage(data);
      else throw new Error('invalid run');
    }).catch(() => { if (!controller.signal.aborted) setError('批次读取失败，请刷新核对。'); });
    return () => controller.abort();
  }, [base, root, cursor, id, refresh]);

  async function recover(action: RecoveryAction, evidence: Record<string, string | number>) {
    if (busy.current || !detail || detail.recovery_action !== action) return;
    busy.current = true; setPending(true);
    try {
      const { data } = await requestJson<Run>(root, base + '/' + detail.run_id + '/' + action, {
        method: 'POST', body: JSON.stringify({ claim_id: detail.claim_id, ...evidence }),
      });
      if (!Number.isSafeInteger(data.run_id)) throw new Error('invalid response');
      setDetail(undefined);
      setId(data.run_id);
      setRefresh(n => n + 1);
    } catch (err) {
      setDetail(undefined);
      if (err instanceof ApiError && err.status === 409) { setRefresh(n=>n+1); return; }
      setError('未能确认操作结果。请刷新核对，不要重复提交。');
    } finally {
      busy.current = false; setPending(false);
    }
  }

  async function cancel() {
    if (!detail || !reason.trim() || busy.current || !detail.actions.includes('cancel')) return;
    busy.current = true; setPending(true);
    try {
      const { data } = await requestJson<Run>(root, base + '/' + detail.run_id + '/cancel', {
        method: 'POST', body: JSON.stringify({ reason: reason.trim() }),
      });
      if (data.run_id !== detail.run_id || data.status !== 'cancelled') throw new Error('invalid response');
      setDetail({ ...detail, ...data, actions: [] });
    } catch (err) {
      setDetail(undefined);
      if (err instanceof ApiError && err.status === 409) { setRefresh(n=>n+1); return; }
      setError('未能确认取消结果，请刷新核对。');
    } finally {
      busy.current = false; setPending(false);
    }
  }

  return <Modal.Backdrop isOpen isDismissable={!pending} onOpenChange={open => { if (!open && !busy.current) close(); }}>
    <Modal.Container className="!justify-end !items-end !p-0"><Modal.Dialog className="!m-0 !ml-auto !h-dvh !max-h-dvh w-full sm:!max-w-xl">
      <Modal.Header><Modal.Heading>批次记录 · {name}</Modal.Heading></Modal.Header>
      <Modal.Body>
        <p>停用周期调度只阻止后续定时提交，已排队批次仍会执行。</p>
        <ReadToast title="批次记录不可用" error={error} />
        <ReadToast loading={!error && !page && !detail} title="正在读取批次…" />
        {page && <div className="divide-y divide-separator">
          {!page.items.length && <p>暂无批次</p>}
          {page.items.map(run => <div className="flex flex-wrap items-center justify-between gap-2 py-3" key={run.run_id}>
            <div><strong>#{run.run_id} · {states[run.status] ?? run.status}</strong>
              <p>{sources[run.source] ?? run.source} · {time(run.queued_at)}</p>
              {run.status === 'partial' && run.target_count === 1
                ? <p>部分完成目标 1</p>
                : <p>目标 {run.target_count} · 成功 {run.successes} · 失败 {run.failures}</p>}</div>
            <Button size="sm" variant="secondary" aria-label={`查看批次 #${run.run_id}`} onPress={() => setId(run.run_id)}>详情</Button>
          </div>)}
          {page.next_cursor && <Button variant="secondary" onPress={() => setCursor(page.next_cursor!)}>下一页</Button>}
        </div>}
        {detail && <>
          <h3 className="font-semibold">#{id} · <span>{states[detail.status] ?? detail.status}</span></h3>
          <p>开始 {time(detail.started_at)} · 结束 {time(detail.finished_at)}</p>
          <p>排队耗时 {duration(detail.queued_at, detail.started_at ?? detail.finished_at)} · 执行耗时 {duration(detail.started_at, detail.finished_at)}</p>
          {detail.reviews && <details><summary className="cursor-pointer">查看核查记录</summary>
            {!detail.reviews.length && <p>暂无可见记录</p>}
            {detail.reviews.map(r => <p key={r.action}>{time(r.created_at)} · {states[r.action] ?? (r.action === 'review' ? '转待核查' : '补跑')}</p>)}
          </details>}
          {detail.replay_of && <p>补跑来源 #{detail.replay_of}</p>}
          {detail.worker_instance && <p className="break-all">执行实例 {detail.worker_instance} · 子进程 {detail.child_pid ?? '未登记'}</p>}
          {detail.progress && <p>最近进度 {detail.progress} · {time(detail.progress_at)}</p>}
          {detail.heartbeat_at && <p>最后心跳 {time(detail.heartbeat_at)}</p>}
          {detail.status === 'running' && !detail.heartbeat_at && <p>暂无心跳，需人工核查。不能据此判断执行已停止。</p>}
          {detail.status === 'running'  && <p>执行中的批次无法取消，刷新可查看最新尝试。</p>}
          {detail.status === 'needs_review' && <p>结果尚未确认，请先核查，勿重复提交。</p>}
          {detail.targets.map(t => <div key={t.target} className="break-all">
            <strong>{t.target === 'system' ? '系统整批' : t.target}</strong>
            {!t.attempts.length && <p>暂无执行记录</p>}
            {t.attempts.map(a => <p key={a.attempt}>第 {a.attempt} 次 · {states[a.display_status ?? a.status] ?? a.status} · 总行数 {a.rows_total} · 写入行 {a.rows_inserted} · 失败行 {a.rows_failed} {a.reason}</p>)}
          </div>)}
          {detail.recovery_action && <RecoveryForm allowPartial={name === 'spu.image_mirror' || name === 'raw.cold_archive'} action={detail.recovery_action} total={detail.target_count} pending={pending} submit={recover} />}
          {detail.status === 'queued'  && detail.actions.includes('cancel') && <>
            <TextField value={reason} onChange={setReason} isDisabled={pending} maxLength={300}><Label>取消理由</Label><Input /></TextField>
            <Button variant="danger" isDisabled={pending || !reason.trim()} onPress={() => void cancel()} aria-label="确认取消排队">取消排队</Button>
          </>}
        </>}
      </Modal.Body>
      <Modal.Footer>
        {id ? <Button variant="secondary" isDisabled={pending} onPress={() => setId(undefined)}>返回列表</Button>
          : cursor && <Button variant="secondary" onPress={() => setCursor(undefined)}>回到最新</Button>}
        <Button variant="secondary" isDisabled={pending} onPress={() => setRefresh(x => x + 1)}>刷新批次</Button>
        <Button isDisabled={pending} onPress={close}>关闭</Button>
      </Modal.Footer>
    </Modal.Dialog></Modal.Container>
  </Modal.Backdrop>;
}

function RecoveryForm({ allowPartial, action, total, pending, submit }: {
  allowPartial: boolean;
  action: RecoveryAction; total: number; pending: boolean;
  submit: (action: RecoveryAction, evidence: Record<string, string | number>) => Promise<void>;
}) {
  const [fields, setFields] = useState<Record<string, string>>({});
  const [choice, setChoice] = useState<'succeeded' | 'failed' | 'partial'>();
  const labels: Record<string, string> = action === 'replay'
    ? { reason: '补跑理由' }
    : action === 'resolve'
      ? { stop_evidence: '原执行停止依据', audit_evidence: '审计记录依据', business_evidence: '业务键核对结果', external_evidence: '外部结果核对依据' }
      : { stop_evidence: '原执行停止依据' };
  const failures = Number(fields.failures);
  const invalid = pending || Object.keys(labels).some(k => !fields[k]?.trim())
    || (action === 'resolve' && (!choice || (choice === 'failed' && (!Number.isInteger(failures) || failures < 1 || failures > total))));
  const payload = Object.fromEntries(Object.keys(labels).map(key => [key, fields[key]?.trim()]));
  return <section className="space-y-3" aria-label="管理员核查">
    <p>{action === 'replay' ? '将按原目标新建批次。请确认可安全重复执行。' :
      '只有在确认原执行已停止后才能继续。心跳中断不能作为停机依据。请勿填写密钥、原始载荷或个人信息。'}</p>
    {Object.entries(labels).map(([key, label]) => <TextField key={key} isDisabled={pending} maxLength={600}
      value={fields[key] ?? ''} onChange={value => setFields(old => ({ ...old, [key]: value }))}>
      <Label>{label}</Label><Input />
    </TextField>)}
    {action === 'resolve' && <>
      <div className="flex gap-2">
        <Button isDisabled={pending} variant={choice === 'succeeded' ? 'primary' : 'secondary'} onPress={() => setChoice('succeeded')}>核实成功</Button>
        {allowPartial && <Button isDisabled={pending} variant={choice === 'partial' ? 'primary' : 'secondary'} onPress={() => setChoice('partial')}>核实部分完成</Button>}
        <Button isDisabled={pending} variant={choice === 'failed' ? 'primary' : 'secondary'} onPress={() => setChoice('failed')}>核实失败</Button>
      </div>
      {choice === 'failed' && <TextField isDisabled={pending} value={fields.failures ?? ''}
        onChange={value => setFields(old => ({ ...old, failures: value }))}>
        <Label>失败目标数（1 至 {total}）</Label><Input inputMode="numeric" />
      </TextField>}
      <p>确认后解除同名阻塞，不会自动补跑。结果不明时请保留待核查状态。</p>
    </>}
    <Button variant="danger" isDisabled={invalid} onPress={() => {
      if (!invalid) void submit(action, action === 'resolve' && choice
        ? { ...payload, outcome: choice, failures: choice === 'failed' ? failures : 0 } : payload);
    }}>{action === 'review' ? '确认已停止，转待核查' : action === 'resolve' ? '确认结果并解除阻塞' : '新建补跑批次'}</Button>
  </section>;
}

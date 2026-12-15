import { Button, Input, Label, Modal, TextField } from '@heroui/react';
import { useEffect, useRef, useState } from 'react';
import { ApiError, requestJson } from '../../shared/api/client';

type Run = {
  run_id: number; source: string; status: string; actions: string[];
  queued_at: string; started_at: string | null; finished_at: string | null;
  target_count: number; successes: number; failures: number;
};
type Page = { items: Run[]; next_cursor: number | null };
type Detail = Run & { targets: { target: string; attempts: {
  attempt: number; status: string; rows_total: number; rows_failed: number; reason: string | null;
}[] }[] };
const states: Record<string, string> = {
  queued: '排队中', running: '执行中', succeeded: '成功', partial: '部分失败',
  failed: '失败', skipped: '已跳过', needs_review: '待核查', cancelled: '已取消',
};
const sources: Record<string, string> = { scheduled: '定时', manual: '手动', cli: '命令行' };
const time = (value: string | null) => value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—';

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
      setError(err instanceof ApiError && err.status === 409 ? '批次已离开队列，无法取消。请刷新查看进度。' : '未能确认取消结果，请刷新核对。');
    } finally {
      busy.current = false; setPending(false);
    }
  }

  return <Modal.Backdrop isOpen isDismissable={!pending} onOpenChange={open => { if (!open && !busy.current) close(); }}>
    <Modal.Container><Modal.Dialog>
      <Modal.Header><Modal.Heading>批次记录 · {name}</Modal.Heading></Modal.Header>
      <Modal.Body>
        <p>停用周期调度只阻止后续定时提交，已排队批次仍会执行。</p>
        {error && <p role="alert">{error}</p>}
        {!error && !page && !detail && <p role="status">正在读取批次…</p>}
        {page && <div className="divide-y divide-separator">
          {!page.items.length && <p>暂无批次</p>}
          {page.items.map(run => <div className="flex flex-wrap items-center justify-between gap-2 py-3" key={run.run_id}>
            <div><strong>#{run.run_id} · {states[run.status] ?? run.status}</strong>
              <p>{sources[run.source] ?? run.source} · {time(run.queued_at)}</p>
              <p>目标 {run.target_count} · 成功 {run.successes} · 失败 {run.failures}</p></div>
            <Button size="sm" variant="secondary" aria-label={`查看批次 #${run.run_id}`} onPress={() => setId(run.run_id)}>详情</Button>
          </div>)}
          {page.next_cursor && <Button variant="secondary" onPress={() => setCursor(page.next_cursor!)}>下一页</Button>}
        </div>}
        {detail && <>
          <h3 className="font-semibold">#{id} · <span>{states[detail.status] ?? detail.status}</span></h3>
          <p>开始 {time(detail.started_at)} · 结束 {time(detail.finished_at)}</p>
          {detail.status === 'running' && <p>执行中的批次无法取消，刷新可查看最新尝试。</p>}
          {detail.status === 'needs_review' && <p>结果尚未确认，请先核查，勿重复提交。</p>}
          {detail.targets.map(t => <div key={t.target} className="break-all">
            <strong>{t.target === 'system' ? '系统整批' : t.target}</strong>
            {!t.attempts.length && <p>暂无执行记录</p>}
            {t.attempts.map(a => <p key={a.attempt}>第 {a.attempt} 次 · {states[a.status] ?? a.status} · 总行数 {a.rows_total} · 失败 {a.rows_failed} {a.reason}</p>)}
          </div>)}
          {detail.status === 'queued' && detail.actions.includes('cancel') && <>
            <TextField value={reason} onChange={setReason} isDisabled={pending} maxLength={300}><Label>取消理由</Label><Input /></TextField>
            <Button variant="danger" isDisabled={pending || !reason.trim()} onPress={() => void cancel()}>确认取消排队</Button>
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

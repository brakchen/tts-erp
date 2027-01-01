import { AgentUpdates } from './AgentUpdates';
import { ReadToast } from '../../shared/read-toast';
import { NoticeToast, type NoticeTone } from '../../shared/notice-toast';
import { Button, Input, Label, TextField } from '@heroui/react';
import { useEffect, useRef, useState } from 'react';
import { pathFor } from '../../shared/api/paths';
import { ApiError } from '../../shared/api/client';
import { errorCopy } from '../../shared/api/error-copy';
import { agents, type Detail, type Hosts, type Phone } from './api';

const limit = 20;
const time = (value: string | null) => value ? new Date(value).toLocaleString('zh-CN') : '暂无';
type Action = { kind: 'policy'; host: Detail; sourceKey: string } | { kind: 'revoke'; host: Detail }
  | { kind: 'route'; host: Detail; phone: Phone };
const routeLabel: Record<string, string> = {
  other_host: '已分配给其他电脑', active: '已分配给本机', pending: '等待分配', conflict: '归属冲突', blocked: '归属已停用', legacy: '使用旧桥接',
};
function phoneStatus(phone: Phone) {
  if (!phone.present || phone.adbState === 'offline') return '已离线';
  if (phone.adbState === 'unauthorized') return '请在手机上确认 USB 调试';
  if (phone.adbState !== 'device') return '等待手机连接';
  return phone.remoteAllowed === false ? '本机未允许远控' : '在线';
}

export default function AgentsPanel({ root, changed, editConfig }: {
  editConfig: boolean; root: string; changed: () => void;
}) {
  const [offset, setOffset] = useState(0);
  const [id, setId] = useState('');
  const [revision, refresh] = useState(0);
  const [page, setPage] = useState<Hosts>();
  const [detail, setDetail] = useState<Detail>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState<{ title: string; tone?: NoticeTone }>();
  const [action, setAction] = useState<Action>();
  const [name, setName] = useState('');
  const prompt = useRef<HTMLElement>(null);
  useEffect(() => { if (action) prompt.current?.focus(); }, [action]);
  const [pending, setPending] = useState(false);
  // biome-ignore lint/correctness/useExhaustiveDependencies: revision 是手动刷新计数器（操作成功后 refresh() 触发），它变化时要重新读取客户机列表和当前详情。
  useEffect(() => {
    let live = true;
    setLoading(true);
    setError('');
    setDetail(undefined);
    setPage(undefined);
    Promise.all([
      agents<Hosts>(root, '?limit=' + limit + '&offset=' + offset),
      id ? agents<Detail>(root, '/' + encodeURIComponent(id)) : undefined,
    ]).then(([list, host]) => {
      if (!live) return;
      if (!Array.isArray(list.items) || !Number.isSafeInteger(list.total)
          || (id && (!host || host.agentId !== id || !Array.isArray(host.devices)))) {
        throw new Error('客户机响应格式错误');
      }
      setPage(list);
      setDetail(host);
    }).catch(e => { if (live) setError(e instanceof DOMException && e.name === "TimeoutError" ? "读取超时，请刷新客户机。" : errorCopy(e)); })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [root, offset, id, revision]);
  async function submit() {
    if (!action || pending) return;
    setPending(true);
    setNotice(undefined);
    setError('');
    try {
      const path = '/' + encodeURIComponent(action.host.agentId);
      if (action.kind === 'policy') {
        await agents(root, path + '/policy', 'PUT', {
          sourceKey: action.sourceKey, expectedAssignmentVersion: action.host.assignmentVersion,
        });
      } else if (action.kind === 'revoke') {
        if (name !== action.host.displayName) return;
        await agents(root, path + '/revoke', 'POST', { reason: 'ADMIN_REVOKE' });
      } else {
        const d = action.phone;
        await agents(root, path + '/routes/' + encodeURIComponent(d.deviceSerial), 'PUT', {
          expectedGeneration: d.routeGeneration, expectedBindingVersion: d.bindingVersion,
          reason: d.routeGeneration && !d.canReapprove ? 'ADMIN_MOVE' : 'ADMIN_APPROVE',
        });
      }
      setNotice({ tone: 'success', title: '操作成功。' });
      changed();
      refresh(n => n + 1);

      setAction(undefined);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        setAction(undefined);
        setNotice({ tone: 'warning', title: '状态冲突，已请求最新数据，请核对后重试。' });
        refresh(n => n + 1);
      } else setError(e instanceof DOMException && e.name === "TimeoutError" ? "请求超时，请刷新核对操作结果。" : errorCopy(e));
    } finally { setPending(false); }
  }
  const locked = !!action || pending;
  const host = action?.host;
  return <section aria-label="客户机管理" className="min-w-0 space-y-4 [overflow-wrap:anywhere]">
    <div className="flex flex-wrap gap-2">
      <Button isDisabled={locked} onPress={() => setNotice({ title: '在设备助手管理窗口粘贴读写或管理员 API Token，点击「连接 ERP」。刷新客户机列表即可查看接入的手机。需要发视频时，再到设备绑定页选择店铺。' })}>连接客户机</Button>
      <Button variant="secondary" isDisabled={locked || loading} onPress={() => refresh(n => n + 1)}>刷新客户机</Button>
      {id && <Button variant="secondary" isDisabled={locked} onPress={() => setId('')}>返回列表</Button>}
    </div>
    <ReadToast title="客户机操作未完成" error={error} />
    <NoticeToast source="agents-notice" title={notice?.title} tone={notice?.tone} timeout={notice?.tone === 'success' ? 4000 : 0} />
    {action && <article tabIndex={-1} ref={prompt} className="space-y-3 rounded-xl border p-4">
      {action.kind === 'policy' ? <p>确认将 {host?.displayName} 指派到 {action.sourceKey}？实际生效以客户机回执为准。</p>
        : action.kind === 'revoke' ? <>
        <p>将断开会话并撤销 {host?.displayName} 的凭证，保留绑定记录。</p>
        <TextField value={name} onChange={setName}><Label>输入完整主机名称确认</Label><Input /></TextField>
      </> : <p>确认将设备 {action.phone.deviceSerial}
        {action.phone.canReapprove ? ' 重新分配给 ' : action.phone.routeGeneration ? ' 移至 ' : ' 分配给 '}{host?.displayName}？原路径将停止使用。</p>}
      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" isDisabled={pending} onPress={() => { setAction(undefined); setError(''); }}>取消</Button>
        <Button variant={action.kind === 'revoke' ? 'danger' : 'primary'} isDisabled={pending ||
          (action.kind === 'revoke' && name !== host?.displayName)} onPress={() => void submit()}>
          {action.kind === 'policy' ? '确认指派' : action.kind === 'route' ? '确认归属' : '确认撤销'}
        </Button>
      </div>
    </article>}
    <ReadToast loading={loading} title="正在读取客户机…" />
    <ReadToast loading={pending} title="正在更新客户机状态…" />
    {detail && <article className="space-y-3 rounded-xl border p-4">
      <h2>{detail.displayName} · {detail.os} {detail.agentVersion}</h2>
      <p>最近心跳　{time(detail.lastHeartbeatAt)} · 扫描 {detail.scan} · 配置 {detail.configState} v{detail.appliedVersion} / v{detail.targetVersion}</p>
      <section className="space-y-2 border-t py-3" aria-label="接入手机">
        <h3>接入手机 · {detail.devices.length} 台</h3>
        <p className="erp-table-meta">在「设备绑定」页选择手机即可远控。仅发视频时需要绑定店铺。</p>
        {!detail.devices.length && <p>暂无接入记录，请检查 USB 连接和调试授权。</p>}
        {detail.devices.map(d => <div className="flex flex-wrap items-center justify-between gap-2 border-t py-3" key={d.deviceSerial}>
          <div className="min-w-0">
            <p>{d.deviceSerial} · {phoneStatus(d)}</p>
            <p className="erp-table-meta">{routeLabel[d.routeState] ?? '待确认归属'}</p>
          </div>
          {d.routeState !== 'active' && <Button isDisabled={locked || detail.status === 'revoked' || !d.present || d.adbState !== 'device' ||
            (d.routeState === 'conflict' && !d.canReapprove)} onPress={() => setAction({ kind: 'route', host: detail, phone: d })}>
            {d.canReapprove ? '修复归属' : d.routeGeneration ? '移机' : '手动分配'}
          </Button>}
        </div>)}
      </section>
      <section className="space-y-2 border-t py-3" aria-label="配置策略">
        <h3>配置策略 · {detail.sourceKey || '未指派'}</h3>
        <p>目标 v{detail.targetVersion} · 已应用 v{detail.appliedVersion} · {detail.configState}</p>
        <p>最后回执 {time(detail.lastAckAt)} · 最近成功 {time(detail.lastAppliedAt)}</p>
        {detail.reasonCode && <p>失败原因　{detail.reasonCode}</p>}
        {editConfig && <a className="underline" href={pathFor(root, '/v2/pages/runtime-configs?section=business')}>编辑与发布运行配置</a>}
        {!detail.templates?.length && <p>暂无已发布模板</p>}
        {detail.templates?.map(t => <div key={t.sourceKey} className="flex flex-wrap items-center justify-between gap-2">
          <span>{t.sourceKey} · 发布版 v{t.sourceVersion}</span>
          <Button variant="secondary" isDisabled={locked || detail.status === 'revoked' || detail.sourceKey === t.sourceKey}
            onPress={() => setAction({ kind: 'policy', host: detail, sourceKey: t.sourceKey })}>
            {detail.sourceKey === t.sourceKey ? '当前模板' : '指派模板'}
          </Button>
        </div>)}
      </section>
      <Button variant="danger" isDisabled={locked || detail.status === 'revoked'} onPress={() => {
        setName(''); setAction({ kind: 'revoke', host: detail });
      }}>撤销客户机</Button>
    </article>}
    {!id && page && <>
      <AgentUpdates root={root} />
      {!page.items.length && <p>暂无客户机</p>}
      {page.items.map(h => <article key={h.agentId} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border p-4">
        <div><h2>{h.displayName} · {h.os}</h2>
          <p>{h.status === 'revoked' ? '已撤销' : h.hostOnline ? '主机在线' : '主机离线'} · {h.gatewayOnline ? '通道在线' : '通道离线'} · {h.onlineCount} 台在线</p>
          <p>扫描 {h.scan} · 配置 {h.configState} · 最近心跳 {time(h.lastHeartbeatAt)}</p></div>
        <Button variant="secondary" isDisabled={locked} onPress={() => setId(h.agentId)}>查看详情</Button>
      </article>)}
      <div className="flex flex-wrap items-center gap-2">
        <Button isDisabled={locked || !offset} onPress={() => setOffset(offset - limit)}>上一页</Button>
        第 {offset / limit + 1} 页 · 共 {page.total} 台
        <Button isDisabled={locked || offset + limit >= page.total} onPress={() => setOffset(offset + limit)}>下一页</Button>
      </div>
    </>}
  </section>;
}

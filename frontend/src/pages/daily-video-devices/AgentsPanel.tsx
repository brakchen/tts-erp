import { Button, Input, Label, TextField } from '@heroui/react';
import { useEffect, useRef, useState } from 'react';
import { pathFor } from '../../shared/api/paths';
import { ApiError } from '../../shared/api/client';
import { errorCopy } from '../../shared/api/error-copy';
import { agents, type Detail, type Hosts, type Phone, type Ticket } from './api';
import type { ShopOption } from './contracts';

const limit = 20;
const time = (value: string | null) => value ? new Date(value).toLocaleString('zh-CN') : '暂无';
type Action = { kind: 'policy'; host: Detail; sourceKey: string } | { kind: 'pair' } | { kind: 'revoke'; host: Detail } | { kind: 'route'; host: Detail; phone: Phone };

export default function AgentsPanel({ root, shops, changed, editConfig }: {
  editConfig: boolean; root: string; shops: ShopOption[]; changed: () => void;
}) {
  const [offset, setOffset] = useState(0);
  const [id, setId] = useState('');
  const [revision, refresh] = useState(0);
  const [page, setPage] = useState<Hosts>();
  const [detail, setDetail] = useState<Detail>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [action, setAction] = useState<Action>();
  const [name, setName] = useState('');
  const [scope, setScope] = useState<number[]>([]);
  const [ticket, setTicket] = useState<Ticket>();
  const prompt = useRef<HTMLElement>(null);
  useEffect(() => { if (action || ticket) prompt.current?.focus(); }, [action, ticket]);
  const [pending, setPending] = useState(false);
  const label = (pk: number) => {
    const shop = shops.find(s => s.id === pk);
    return shop?.shop_alias || shop?.account_name || shop?.shop_id || '店铺 #' + pk;
  };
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
          || (id && (!host || host.agentId !== id || !Array.isArray(host.devices) || !Array.isArray(host.shopPks)))) {
        throw new Error('客户机响应格式错误');
      }
      setPage(list);
      setDetail(host);
    }).catch(e => { if (live) setError(e instanceof DOMException && e.name === "TimeoutError" ? "读取超时，请刷新客户机。" : errorCopy(e)); })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [root, offset, id, revision]);
  useEffect(() => {
    if (!ticket) return;
    const handle = setTimeout(() => setTicket(undefined), Math.max(0, Date.parse(ticket.expiresAt) - Date.now()));
    return () => clearTimeout(handle);
  }, [ticket]);

  async function submit() {
    if (!action || pending) return;
    setPending(true);
    setNotice('');
    setError('');
    try {
      if (action.kind === 'pair') {
        const result = await agents<Ticket>(root, '/enrollments', 'POST', { displayName: name.trim(), shopPks: scope });
        if (typeof result.code !== "string" || !result.code || !Number.isFinite(Date.parse(result.expiresAt))) throw new Error();
        setTicket(result);
      } else {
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
            reason: d.routeGeneration ? 'ADMIN_MOVE' : 'ADMIN_APPROVE',
          });
        }
        setNotice('操作成功，正在更新客户机状态。');
        changed();
        refresh(n => n + 1);
      }
      setAction(undefined);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        setAction(undefined);
        setNotice('状态冲突，已请求最新数据，请核对后重试。');
        refresh(n => n + 1);
      } else setError(e instanceof DOMException && e.name === "TimeoutError" ? "请求超时，请刷新核对操作结果。" : errorCopy(e));
    } finally { setPending(false); }
  }
  const locked = !!action || !!ticket || pending;
  const host = action && action.kind !== 'pair' ? action.host : undefined;
  return <section aria-label="客户机管理" className="min-w-0 space-y-4 [overflow-wrap:anywhere]">
    <div className="flex flex-wrap gap-2">
      <Button isDisabled={locked} onPress={() => { setName(''); setScope([]); setAction({ kind: 'pair' }); }}>配对客户机</Button>
      <Button variant="secondary" isDisabled={locked || loading} onPress={() => refresh(n => n + 1)}>刷新客户机</Button>
      {id && <Button variant="secondary" isDisabled={locked} onPress={() => setId('')}>返回列表</Button>}
    </div>
    {error && <p role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {ticket && <article tabIndex={-1} ref={prompt} className="space-y-3 rounded-xl border p-4">
      <h3>一次性注册码</h3><code className="break-all">{ticket.code}</code>
      <p>仅显示一次，请在 {time(ticket.expiresAt)} 前在目标主机输入。</p>
      <Button onPress={() => setTicket(undefined)}>已记录，关闭</Button>
    </article>}
    {action && <article tabIndex={-1} ref={prompt} className="space-y-3 rounded-xl border p-4">
      {action.kind === 'pair' ? <>
        <TextField value={name} onChange={setName} maxLength={64}><Label>客户机名称</Label><Input /></TextField>
        <fieldset><legend>授权店铺</legend>
          {!shops.length && <p>暂无可授权店铺，请检查店铺权限。</p>}
          {shops.map(s => <label key={s.id} className="flex min-h-11 items-center gap-2">
            <input type="checkbox" checked={scope.includes(s.id)} onChange={e => setScope(e.target.checked ? [...scope, s.id] : scope.filter(pk => pk !== s.id))} />
            {label(s.id)} #{s.id}
          </label>)}
        </fieldset><p>确认名称和店铺后生成注册码，同一授权的旧码将失效。</p>
      </> : action.kind === 'policy' ? <p>确认将 {host?.displayName} 指派到 {action.sourceKey}？实际生效以客户机回执为准。</p>
        : action.kind === 'revoke' ? <>
        <p>将断开会话并撤销 {host?.displayName} 的凭证，保留绑定记录。</p>
        <TextField value={name} onChange={setName}><Label>输入完整主机名称确认</Label><Input /></TextField>
      </> : <p>确认将 {label(action.phone.shopPk)} 的设备 {action.phone.deviceSerial}
        {action.phone.routeGeneration ? ' 移至 ' : ' 分配给 '}{host?.displayName}？原路径将停止使用。</p>}
      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" isDisabled={pending} onPress={() => { setAction(undefined); setError(''); }}>取消</Button>
        <Button variant={action.kind === 'revoke' ? 'danger' : 'primary'} isDisabled={pending ||
          (action.kind === 'pair' && (!name.trim() || !scope.length)) ||
          (action.kind === 'revoke' && name !== host?.displayName)} onPress={() => void submit()}>
          {action.kind === 'pair' ? '确认生成注册码' : action.kind === 'policy' ? '确认指派' : action.kind === 'route' ? '确认归属' : '确认撤销'}
        </Button>
      </div>
    </article>}
    {loading && <p role="status">正在读取客户机…</p>}
    {detail && <article className="space-y-3 rounded-xl border p-4">
      <h2>{detail.displayName} · {detail.os} {detail.agentVersion}</h2>
      <p>授权店铺　{detail.shopPks.map(label).join('、')}</p>
      <p>最近心跳　{time(detail.lastHeartbeatAt)} · 扫描 {detail.scan} · 配置 {detail.configState} v{detail.appliedVersion} / v{detail.targetVersion}</p>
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
      {!detail.devices.length && <p>暂无授权设备</p>}
      {detail.devices.filter(d => detail.shopPks.includes(d.shopPk)).map(d =>
        <div className="flex flex-wrap items-center justify-between gap-2 border-t py-3" key={d.deviceSerial}>
          <span>{label(d.shopPk)} · {d.deviceSerial} · {d.adbState} · {d.routeState}</span>
          <Button isDisabled={locked || detail.status === 'revoked' || !d.present || d.adbState !== 'device' ||
            d.routeState === 'conflict' || d.routeState === 'active'} onPress={() => setAction({ kind: 'route', host: detail, phone: d })}>
            {d.routeGeneration ? '移机' : '审批归属'}
          </Button>
        </div>)}
    </article>}
    {!id && page && <>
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

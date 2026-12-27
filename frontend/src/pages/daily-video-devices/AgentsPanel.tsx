import { AgentUpdates } from './AgentUpdates';
import { ReadToast } from '../../shared/read-toast';
import { NoticeToast, type NoticeTone } from '../../shared/notice-toast';
import { Button, Input, Label, TextField } from '@heroui/react';
import { useEffect, useRef, useState } from 'react';
import { pathFor } from '../../shared/api/paths';
import { ApiError } from '../../shared/api/client';
import { errorCopy } from '../../shared/api/error-copy';
import { agents, grantShop, validShopGrantCandidates, type Detail, type Hosts, type Phone, type ShopGrantCandidate } from './api';
import type { ShopOption } from './contracts';

const limit = 20;
const time = (value: string | null) => value ? new Date(value).toLocaleString('zh-CN') : '暂无';
type Action = { kind: 'policy'; host: Detail; sourceKey: string } | { kind: 'revoke'; host: Detail }
  | { kind: 'route'; host: Detail; phone: Phone } | { kind: 'grant'; host: Detail; phone: ShopGrantCandidate };
const confirmedGrant = '店铺已授权。请在助手下次上报后刷新客户机，查看设备归属。';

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
  const [notice, setNotice] = useState<{ title: string; tone?: NoticeTone }>();
  const [action, setAction] = useState<Action>();
  const [name, setName] = useState('');
  const prompt = useRef<HTMLElement>(null);
  useEffect(() => { if (action) prompt.current?.focus(); }, [action]);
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
          || (id && (!host || host.agentId !== id || !Array.isArray(host.devices) || !Array.isArray(host.shopPks)
            || !validShopGrantCandidates(host.shopGrantCandidates)))) {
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
      } else if (action.kind === 'grant') {
        await grantShop(root, action.host.agentId, action.phone);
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
      setNotice({ tone: 'success', title: action.kind === 'grant' ? confirmedGrant : '操作成功。' });
      changed();
      refresh(n => n + 1);

      setAction(undefined);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        setAction(undefined);
        const offline = action.kind === 'grant' && (e.code === 'DEVICE_OFFLINE' ||
          (typeof e.detail === 'object' && e.detail !== null && 'code' in e.detail && e.detail.code === 'DEVICE_OFFLINE'));
        setNotice({ tone: 'warning', title: offline ? '设备已离线，请检查手机与电脑的连接，再刷新客户机。' : '状态冲突，已请求最新数据，请核对后重试。' });
        refresh(n => n + 1);
      } else if (action.kind === 'grant' && (!(e instanceof ApiError) || e.status < 400 || e.status >= 500)) {
        setAction(undefined);
        setNotice({ tone: 'warning', title: '未能确认授权结果。已请求最新数据，请核对授权店铺。' });
        refresh(n => n + 1);
      } else setError(e instanceof DOMException && e.name === "TimeoutError" ? "请求超时，请刷新核对操作结果。" : errorCopy(e));
    } finally { setPending(false); }
  }
  const locked = !!action || pending;
  const host = action?.host;
  return <section aria-label="客户机管理" className="min-w-0 space-y-4 [overflow-wrap:anywhere]">
    <div className="flex flex-wrap gap-2">
      <Button isDisabled={locked} onPress={() => setNotice({ title: '在设备助手管理窗口粘贴读写或管理员 API Token，点击「连接 ERP」。刷新客户机列表后，在 ERP 后台管理手机和店铺绑定。' })}>连接客户机</Button>
      <Button variant="secondary" isDisabled={locked || loading} onPress={() => refresh(n => n + 1)}>刷新客户机</Button>
      {id && <Button variant="secondary" isDisabled={locked} onPress={() => setId('')}>返回列表</Button>}
    </div>
    <ReadToast title="客户机操作未完成" error={error} />
    <NoticeToast source="agents-notice" title={notice?.title} tone={notice?.tone} timeout={notice?.tone === 'success' ? 4000 : 0} />
    {action && <article tabIndex={-1} ref={prompt} className="space-y-3 rounded-xl border p-4">
      {action.kind === 'policy' ? <p>确认将 {host?.displayName} 指派到 {action.sourceKey}？实际生效以客户机回执为准。</p>
        : action.kind === 'grant' ? <>
        <h3>确认给「{action.host.displayName}」增加 1 家店铺的授权？</h3>
        <p>手机 {action.phone.deviceSerial} 绑定了「{label(action.phone.shopPk)}」。本次授权覆盖整家店铺，包括今后接入这台电脑的其他手机。</p>
        <p>此操作不会更改手机与店铺的绑定，也不会将设备从其他客户机移走。</p>
      </>
        : action.kind === 'revoke' ? <>
        <p>将断开会话并撤销 {host?.displayName} 的凭证，保留绑定记录。</p>
        <TextField value={name} onChange={setName}><Label>输入完整主机名称确认</Label><Input /></TextField>
      </> : <p>确认将 {label(action.phone.shopPk)} 的设备 {action.phone.deviceSerial}
        {action.phone.canReapprove ? ' 重新分配给 ' : action.phone.routeGeneration ? ' 移至 ' : ' 分配给 '}{host?.displayName}？原路径将停止使用。</p>}
      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" isDisabled={pending} onPress={() => { setAction(undefined); setError(''); }}>取消</Button>
        <Button variant={action.kind === 'revoke' ? 'danger' : 'primary'} isDisabled={pending ||
          (action.kind === 'revoke' && name !== host?.displayName)} onPress={() => void submit()}>
          {action.kind === 'policy' ? '确认指派' : action.kind === 'route' ? '确认归属' : action.kind === 'grant' ? '确认授权 1 家店铺' : '确认撤销'}
        </Button>
      </div>
    </article>}
    <ReadToast loading={loading} title="正在读取客户机…" />
    <ReadToast loading={pending} title="正在更新客户机状态…" />
    {detail && <article className="space-y-3 rounded-xl border p-4">
      <h2>{detail.displayName} · {detail.os} {detail.agentVersion}</h2>
      <p>授权店铺　{detail.shopPks.map(label).join('、')}</p>
      <p>最近心跳　{time(detail.lastHeartbeatAt)} · 扫描 {detail.scan} · 配置 {detail.configState} v{detail.appliedVersion} / v{detail.targetVersion}</p>
      {!!detail.shopGrantCandidates?.length && <section className="space-y-2 border-t py-3" aria-label="本机在线，店铺未授权">
        <h3>本机在线，店铺未授权</h3>
        <p>助手已检测到以下手机。请核对绑定店铺，再决定是否授权这台电脑。</p>
        {detail.shopGrantCandidates.map(phone => <div key={phone.deviceSerial} className="flex flex-wrap items-center justify-between gap-2">
          <span className="min-w-0">{label(phone.shopPk)} · {phone.deviceSerial}</span>
          <Button variant="secondary" isDisabled={locked || detail.status === 'revoked'}
            onPress={() => setAction({ kind: 'grant', host: detail, phone })}>补充店铺授权</Button>
        </div>)}
      </section>}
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
            (d.routeState === 'conflict' && !d.canReapprove) || d.routeState === 'active'} onPress={() => setAction({ kind: 'route', host: detail, phone: d })}>
            {d.canReapprove ? '修复归属' : d.routeGeneration ? '移机' : '手动分配'}
          </Button>
        </div>)}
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

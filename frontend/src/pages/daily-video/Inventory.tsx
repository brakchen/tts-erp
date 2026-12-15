import { Button, Table } from '@heroui/react';
import { useState } from 'react';
import { requestJson } from '../../shared/api/client';
import { Pagination } from './Facts';
import type { DailyOverview, DeviceRun, InventoryItem, Page, ShopRow } from './contracts';
import { useDailyPage } from './useDailyPage';
import { useVideoRead } from './useVideoRead';

type Props = { root: string; revision: number; auto: boolean; visible: boolean; control?: (serial: string) => void };
type Detail = ShopRow & {shopAnalytics?: string; deviceRuns: DeviceRun[]; currentDevices?: import('../daily-video-devices/contracts').DeviceBinding[]; unassigned: number};
const labels: Record<string, string> = {
  not_started: '未启动', pending: '待清点', scanning: '清点中', failed: '清点失败', ready: '已清点',
  legacy: '未记录', empty: '无素材', waiting_devices: '等待可用设备', waiting_original_device: '等待原机',
  material_blocked: '素材受阻', publishing: '发布中', finished: '已结束', verifying: '待核对',
  confirmed: '已确认', unsent: '未发', pendingVerification: '待核对', ORIGINAL_DEVICE_OFFLINE: '原机离线',
  BINDING_CHANGED: '绑定已变更', HUMAN_REQUIRED: '需要人工处理', PENDING_VERIFICATION: '等待作品核验',
  auth_rejected: '平台拒绝授权，请检查店铺凭据', granted: '已记录分析权限', not_authorized: '店铺未授权', expired: '店铺授权已过期', unknown_scope: '授权范围未记录',
  missing_scope: '缺少店铺分析权限', unavailable: '店铺查询暂不可用', incomplete: '店铺数据不完整',
  not_found: '未查到匹配作品，分析数据可能延迟', ambiguous: '匹配不唯一', invalid_marker: '缺少有效标记',
  DISPLAY_NOT_CONFIGURED: '缺少作品查询授权', DISPLAY_UNAVAILABLE: '作品查询暂不可用',
  DISPLAY_NOT_UNIQUE_OR_MISSING: '未找到唯一公开作品', PLATFORM_ID_CONFLICT: '作品 ID 已归属其他视频',
  PLATFORM_PROOF_REQUIRED: '等待平台凭据', PLATFORM_PROOF_TIME_MISMATCH: '作品时间与原运行不符',
  INVALID_PUBLICATION_EVIDENCE: '凭据与原运行不符',
  DUPLICATE_CONTENT: '内容重复', SPU_BLOCKED: '同商品有异常', SCAN_FAILED: '读取素材失败',
};
function decode(value: unknown): DailyOverview {
  const data = value as DailyOverview;
  if (!Array.isArray(data?.shops) || !data.businessDate || data.shops.some(s => !s.devices || !s.closeout))
    throw new Error('每日任务响应格式错误');
  return data;
}

function ShopLookup({root, path}: {root: string; path: string}) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const lookup = async () => {
    setBusy(true);
    setMessage('');
    try {
      const {data} = await requestJson<{state: string; candidateId?: string}>(root, path, {cache: 'no-store'});
      setMessage(data.state === 'candidate' && typeof data.candidateId === 'string' && /^[1-9][0-9]{0,19}$/.test(data.candidateId)
        ? '候选作品 ID ' + data.candidateId + ' · 仍待核验' : labels[data.state] ?? '无法核对店铺数据');
    } catch {
      setMessage('查询失败，请核对权限和任务状态');
    } finally {
      setBusy(false);
    }
  };
  return <span><Button size="sm" variant="secondary" isDisabled={busy} onPress={() => void lookup()}>
    {busy ? '查询中' : '查店铺作品 ID'}</Button> <span role="status">{message}</span></span>;
}

function Files({ root, revision, auto, visible, path, control, shop }: Props & {path: string; shop: ShopRow}) {
  const [filter, setFilter] = useState('');
  const detail = useVideoRead(root, path, (v) => {
    const row = v as Detail;
    if (row.shopPk !== shop.shopPk || !Array.isArray(row.deviceRuns)) throw new Error('每日任务响应格式错误');
    return row;
  }, revision, auto, visible);
  const files = useDailyPage<InventoryItem>(root, path + '/items' + filter, (value) => {
    const page = value as Page<InventoryItem> & { asOf: string };
    if (!Array.isArray(page?.items)) throw new Error('每日任务响应格式错误');
    return {...page, serverTime: page.asOf};
  }, revision, auto, visible);
  return <section className="erp-panel space-y-3" aria-label="店铺清单">
    <h3 className="text-lg font-semibold">{shop.shopName} · 设备与账号</h3>
    {(detail.error || files.error) && <p role="alert">详情刷新失败，数据可能过期。</p>}
    {control && detail.data?.shopAnalytics && <p>店铺视频分析 · {labels[detail.data.shopAnalytics] ?? '未知'}</p>}
    {detail.data && <p>尚未分配 {detail.data.unassigned} 条</p>}
    {detail.data?.currentDevices?.map(d => <div key={d.deviceSerial}>
      {d.machineLabel} · {d.connectionHost || '主机未上报'} · {d.currentOperation || d.resourceState} {d.controlReason}
      {control && d.canControl && !detail.error && <Button size="sm" variant="secondary" onPress={() => control(d.deviceSerial)}>远控 {d.deviceSerial}</Button>}
    </div>)}
    <div className="grid gap-3 md:grid-cols-2">{detail.data?.deviceRuns.map(d =>
      <div className="rounded-xl border border-default p-3 space-y-2" key={d.deviceSerial}>
        <strong>{d.machineIndex} 号机 · {d.machineLabel}</strong> <code>{d.deviceSerial}</code>
        <p>当前{!d.current ? '绑定已变更' : d.current.online ? '在线' : '离线'} · 已确认 {d.confirmed} / {d.expected}</p>
        {d.accounts.map(a => <div key={a.slot}><Button size="sm" variant="tertiary" onPress={() =>
          setFilter('?' + new URLSearchParams({deviceSerial: d.deviceSerial, accountSlot: String(a.slot)}))}>
          {a.slot} · {a.username} · 已确认 {a.confirmed} / {a.expected} · 待核 {a.pendingVerification}</Button></div>)}
      </div>)}</div>
    <div className="flex flex-wrap gap-2">{['', 'pendingVerification', 'unsent', 'confirmed'].map(k =>
      <Button key={k} size="sm" variant="secondary" onPress={() => setFilter(k ? '?bucket=' + k : '')}>{labels[k] ?? '全部文件'}</Button>)}</div>
    {files.data?.items.map(i => <div key={i.publicationKey} className="flex flex-wrap gap-x-4 border-b border-default py-2 text-sm">
      <strong>SPU {i.productId}</strong><span className="break-all">{i.relativePath}</span>
      <span>{i.deviceSerial ?? '尚未分配'} {i.expectedAccount} {i.deviceOrder != null && '第 ' + i.deviceOrder + ' 条'}</span>
      <span>{labels[i.bucket]}</span>
      {i.platformVideoId && <span>作品 ID <code>{i.platformVideoId}</code></span>}
      {i.verifiedAt && <span>核验时间 <time dateTime={i.verifiedAt}>{new Date(i.verifiedAt).toLocaleString('zh-CN')}</time></span>}
      {!!i.evidenceRefs?.length && <details><summary>核验凭据</summary>
        {i.evidenceRefs.map(ref => <code key={ref} className="block break-all">{ref}</code>)}</details>}
      {i.bucket === 'pendingVerification' && <span>仅核验原记录，请勿重发</span>}
      {control && !detail.error && !files.error && detail.data?.shopAnalytics === 'granted' && i.bucket === 'pendingVerification' &&
        <ShopLookup root={root} path={path + '/items/' + encodeURIComponent(i.publicationKey) + '/shop-video'} />}
      {i.issueCode && <span>素材异常或执行错误 · {labels[i.issueCode] ?? i.issueCode}</span>}
      {i.musicStatus && <span>音乐 · {i.musicStatus}</span>}
    </div>)}
    <Pagination name="清单文件" {...files} />
  </section>;
}

export function Inventory(props: Props) {
  const [day, setDay] = useState('');
  const [filter, setFilter] = useState('');
  const [selected, setSelected] = useState<number>();
  const query = new URLSearchParams();
  if (day) query.set('businessDate', day);
  if (filter) query.set(filter, 'true');
  const base = '/v2/daily-video/days';
  const result = useVideoRead(props.root, base + (query.size ? '?' + query : ''), decode, props.revision, props.auto, props.visible);
  const data = result.data;
  const shop = data?.shops.find(s => s.shopPk === selected);
  return <section aria-label="店铺发布进度" className="min-w-0 space-y-3">
    <div className="flex flex-wrap items-center gap-3">
      <h2 className="text-xl font-semibold">店铺发布进度</h2>
      <label>业务日期 <input type="date" value={day || data?.businessDate || ''} onChange={e => {setDay(e.target.value); setSelected(undefined);}} /></label>
      <Button variant="tertiary" size="sm" onPress={() => setDay('')}>今天</Button>
      {[['', '全部店铺'], ['exceptions', '仅异常'], ['incomplete', '未完成']].map(([k, text]) =>
        <Button size="sm" key={k} variant={filter === k ? 'primary' : 'secondary'} onPress={() => setFilter(k)}>{text}</Button>)}
    </div>
    {result.error && <p role="alert">清单读取失败，数据可能过期。</p>}
    {data && <>
      <p className="text-sm text-muted">{data.startState === 'started' ? '已启动' : '未启动'} · 已知应发 {data.knownExpected} 条 · 未清点 {data.unscanned} 店 · 最近刷新 {data.updatedAt}</p>
      <Table variant="secondary" className="erp-table"><Table.ScrollContainer className="erp-table-scroll">
        <Table.Content aria-label="店铺清单进度" className="erp-table-content min-w-[60rem]"><Table.Header className="erp-table-head">
          {['店铺', '状态', '商品 / 应发', '已确认', '待核对', '未发', '进度', '在线 / 参与', '收尾', '详情'].map((title, i) =>
            <Table.Column className="erp-table-column" key={title} isRowHeader={i === 0}>{title}</Table.Column>)}
        </Table.Header><Table.Body className="erp-table-body" renderEmptyState={() => <p>没有符合条件的可见店铺。</p>}>
          {data.shops.map(s => <Table.Row id={s.shopPk} key={s.shopPk} className="erp-table-row">
            <Table.Cell className="erp-table-cell">{s.shopName}</Table.Cell>
            <Table.Cell className="erp-table-cell"><p>{labels[s.workState] ?? s.workState}</p>{s.primaryReason && <small>{labels[s.primaryReason.code] ?? s.primaryReason.label}</small>}</Table.Cell>
            <Table.Cell className="erp-table-cell">{s.spuCount ?? '—'} / {s.expected ?? '—'}</Table.Cell>
            <Table.Cell className="erp-table-cell">{s.confirmed ?? '—'}</Table.Cell>
            <Table.Cell className="erp-table-cell">{s.pendingVerification ?? '—'}</Table.Cell>
            <Table.Cell className="erp-table-cell">{s.unsent ?? '—'}</Table.Cell>
            <Table.Cell className="erp-table-cell">{s.progress ? s.progress.percent + '%' : '—'}</Table.Cell>
            <Table.Cell className="erp-table-cell">{s.devices.online} / {s.devices.participating}</Table.Cell>
            <Table.Cell className="erp-table-cell">{s.closeout.done} / {s.closeout.total}{s.closeout.failed > 0 && ' · 失败 ' + s.closeout.failed}</Table.Cell>
            <Table.Cell className="erp-table-cell">{data.batchId && data.mode === 'inventory_v2' && <Button size="sm" variant="secondary" onPress={() => setSelected(selected === s.shopPk ? undefined : s.shopPk)}>{selected === s.shopPk ? '收起' : '查看清单'}</Button>}</Table.Cell>
          </Table.Row>)}
        </Table.Body></Table.Content>
      </Table.ScrollContainer></Table>
      {shop && data.batchId && <Files {...props} key={data.batchId + selected} shop={shop} path={base + '/' + data.batchId + '/shops/' + selected} />}
    </>}
  </section>;
}

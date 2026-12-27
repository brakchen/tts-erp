import AgentsPanel from './AgentsPanel';
import { ReadToast } from '../../shared/read-toast';
import { NoticeToast } from '../../shared/notice-toast';
import { displayShopName } from '../../shared/shop-name';
import DeviceControlDialog from '../../shared/device-control/DeviceControlDialog';
import PageIntro from '../../shared/PageIntro';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import { useEffect, useRef, useState } from 'react';
import { Button, Checkbox, Chip, Input, Label, ListBox, Modal, Select, Table, TextField } from '@heroui/react';
import { ApiError, requestJson } from '../../shared/api/client';
import { errorCopy, isNetworkError } from '../../shared/api/error-copy';
import type { PageProps } from '../../shared/contracts';
import { useOperationToast } from '../../shared/operation-toast';
import { useRealtimeRead } from '../../shared/realtime';
import { decodeBindingList, decodeShopOptions, type Device, type DeviceBinding, type ShopOption } from './contracts';

interface Draft { deviceSerial: string; shopPk: string; machineLabel: string; machineIndex: string }
type Dialog = { kind: 'create'; deviceSerial?: string } | { kind: 'edit'; binding: DeviceBinding };
type FieldKey = keyof Draft;

const columns = [
  ['选择', 56], ['手机', 175], ['在线', 215], ['操作', 320], ['发布绑定', 205],
] as const;
const SERIAL_PATTERN = /^[A-Za-z0-9]{4,64}$/;
const fieldLabels: Record<FieldKey, string> = {
  deviceSerial: '设备序列号', shopPk: '绑定店铺', machineLabel: '机号标签', machineIndex: '机号',
};

function localTime(value: string) {
  const time = new Date(value);
  return Number.isFinite(time.getTime()) ? time.toLocaleString('zh-CN') : value;
}

function Readiness({binding}: {binding: Device}) {
  const labels: Record<string, string> = {DEVICE_BRIDGE_NOT_CONFIGURED: '远控未配置', OCCUPIED: '设备被占用',
    OFFLINE: '设备离线', DISABLED: '已停用', leased: '执行占用', quarantined: '隔离中', remote: '远控中', idle: '空闲',
    precheck_device: '账号预检', publish_one: '发布视频', verify_submission: '作品核验',
    closeout_device: '设备收尾', verify_human_resolution: '人工复查'};
  const state = binding.currentOperation || binding.resourceState;
  return <div className="erp-table-meta space-y-1">
    <p>{binding.connectionHost || '主机未上报'} · {state ? labels[state] ?? state : '占用未知'}</p>
    {binding.enabled && <p>{binding.publishAuthorized ? '发布已授权，仍需预检' : '无发布授权'}</p>}
    {binding.canControl && <p>可申请远控</p>}
    {binding.lastSeenAt && <p>最近上报 {localTime(binding.lastSeenAt)}</p>}
  </div>;
}

const reasons: Record<string, string> = {
  OFFLINE: '旧版桥接未检测到在线手机', DEVICE_BRIDGE_NOT_CONFIGURED: '旧版桥接未配置',
  INVENTORY_BUSY: '每日发布占用，等待安全交还', DEVICE_BUSY: '自动任务占用，可申请强抢', DEVICE_CONTROL_OCCUPIED: '有人操控，可申请强抢',
  NO_PERMISSION: '无远控权限', BINDING_DISABLED: '旧版桥接的设备绑定已停用', ROUTE_PENDING: '等待设备归属同步',
  ROUTE_CONFLICT: '归属冲突', HOST_OFFLINE: '主机离线', SCAN_FAILED: '扫描失败',
  DEVICE_UNAUTHORIZED: '请在手机上允许 USB 调试', AGENT_UPDATING: '助手更新中，请稍后重试', DEVICE_OFFLINE: '设备离线', POLICY_PENDING: '等待策略生效',
  POLICY_DISABLED: '策略已禁用', LOCAL_PAUSED: '本机暂停', CHANNEL_OFFLINE: '通道离线',
};
function ControlReason({ binding }: { binding: Device }) {
  return binding.canControl === false
    ? <small className="block">{reasons[binding.controlReason ?? ''] ?? '当前不可远控'}</small> : null;
}
function PresenceChip({ binding }: { binding: Device }) {
  if (binding.online) return <Chip size="sm" variant="soft" color="success">在线</Chip>;
  if (binding.adbState === 'unauthorized') return <Chip size="sm" variant="soft" color="warning">未授权</Chip>;
  if (binding.adbState) return <Chip size="sm" variant="soft" color="default">离线</Chip>;
  return <Chip size="sm" variant="soft" color="default">未知</Chip>;
}

function validate(draft: Draft, editing: boolean): Record<string, string> {
  const errors: Record<string, string> = {};
  if (!editing && !SERIAL_PATTERN.test(draft.deviceSerial.trim())) errors.deviceSerial = '4–64 位字母或数字';
  if (!draft.shopPk) errors.shopPk = '请选择店铺';
  if (!draft.machineLabel.trim()) errors.machineLabel = '请填写机号标签';
  if (!/^\d+$/.test(draft.machineIndex.trim()) || Number(draft.machineIndex) < 1) errors.machineIndex = '机号为不小于 1 的整数';
  return errors;
}

function controlDisabled(device: Device, canWrite: boolean, pending: boolean) {
  const legacyDisabled = device.transport !== 'agent-stream-v1' && !device.enabled;
  return !canWrite || pending || legacyDisabled || (!device.canControl && !device.canForce);
}

function deviceName(device: Device) {
  return device.shopPk === null ? '手机 ' + device.deviceSerial : `${device.machineIndex} 号机 ${device.machineLabel}`;
}

function PublishStatus({ device }: { device: Device }) {
  return <Chip size="sm" variant="soft" color={device.enabled ? 'success' : 'default'}>
    {device.shopPk === null ? '未绑定' : device.enabled ? '已启用' : '已停用'}
  </Chip>;
}

interface DeviceActions {
  canWrite: boolean;
  pending: boolean;
  onControl: (device: Device) => void;
  onBind: (serial: string) => void;
  onEdit: (binding: DeviceBinding) => void;
  onToggle: (binding: DeviceBinding) => void;
  onDelete: (binding: DeviceBinding) => void;
}

function Actions({ device, actions, mobile }: { device: Device; actions: DeviceActions; mobile?: boolean }) {
  const { canWrite, pending } = actions;
  const size = mobile ? 'md' : 'sm';
  const button = mobile ? 'h-11 w-full' : undefined;
  return <div className={mobile ? 'grid grid-cols-2 gap-2' : 'flex flex-wrap gap-2'}>
    <Button size={size} className={button} isDisabled={controlDisabled(device, canWrite, pending)}
      onPress={() => actions.onControl(device)}>远程操控</Button>
    {device.shopPk === null
      ? <Button size={size} className={button} variant="secondary" isDisabled={!canWrite || pending} onPress={() => actions.onBind(device.deviceSerial)}>去绑定</Button>
      : <>
        <Button size={size} className={button} variant="secondary" isDisabled={!canWrite || pending} onPress={() => actions.onEdit(device)}>编辑</Button>
        <Button size={size} className={button} variant={device.enabled ? 'danger' : 'secondary'} isDisabled={!canWrite || pending}
          onPress={() => actions.onToggle(device)}>{device.enabled ? '停用发布' : '启用发布'}</Button>
        <Button size={size} className={button} variant="danger" isDisabled={!canWrite || pending} onPress={() => actions.onDelete(device)}>删除</Button>
      </>}
  </div>;
}

function DeviceCard({ device, actions, selected, shopName, onSelect }: {
  device: Device; actions: DeviceActions; selected: boolean;
  shopName: (shopPk: number) => string;
  onSelect: (selected: boolean) => void;
}) {
  return <article aria-label={deviceName(device)} className="min-w-0 space-y-3 rounded-xl border border-default p-4 [overflow-wrap:anywhere]">
    <div className="flex items-start justify-between gap-3">
      <div className="flex min-w-0 items-start gap-2">
        {device.shopPk !== null && <Checkbox slot={null} aria-label={`选择设备绑定 ${device.deviceSerial}`} isSelected={selected} onChange={onSelect}>
          <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
        </Checkbox>}
        <div className="min-w-0">
          <p className="erp-table-primary">{device.shopPk === null ? '助手接入的手机' : device.machineIndex + ' 号机 · ' + device.machineLabel}</p>
          <p className="erp-table-id break-all">{device.deviceSerial}</p>
        </div>
      </div>
      <PresenceChip binding={device} />
    </div>
    <div className="space-y-1">
      <Readiness binding={device} />
      <ControlReason binding={device} />
    </div>
    <div className="flex flex-wrap items-center gap-2 border-t pt-3 text-sm">
      <span className="text-muted">视频发布</span>
      <PublishStatus device={device} />
      {device.shopPk === null ? <span className="erp-table-meta">远控无需绑定</span> : <span>{shopName(device.shopPk)}</span>}
    </div>
    {device.updatedAt && <p className="erp-table-meta">绑定更新 {localTime(device.updatedAt)}</p>}
    <Actions actions={actions} device={device} mobile />
  </article>;
}

export default function DailyVideoDevices({ bootstrap }: PageProps) {
  const [agentsOpen, showAgents] = useState(false);
  const canWrite = bootstrap.roleCapabilities?.readwrite === true;
  const [refresh, setRefresh] = useState(0);
  const list = useRealtimeRead<Device[]>({
    root: bootstrap.rootPath, path: '/v2/daily-video/device-bindings', decode: (value) => decodeBindingList(value),
    revision: refresh, intervalMs: 30_000, message: errorCopy,
  });
  const [shops, setShops] = useState<{ loading: boolean; options?: ShopOption[]; error?: string }>({ loading: true });
  const [shopFilter, setShopFilter] = useState('all');
  const [dialog, setDialog] = useState<Dialog>();
  const [toggle, setToggle] = useState<DeviceBinding>();
  const [selected, setSelected] = useState<string[]>([]);
  const [deleteTargets, setDeleteTargets] = useState<DeviceBinding[]>();
  const [control, setControl] = useState<{ deviceSerial: string; title: string }>();
  const [pending, setPending] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const requestId = useRef('');
  const mounted = useRef(true);
  const notify = useOperationToast();

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useEffect(() => { if (list.data) setSelected([]); }, [list.data]);

  useEffect(() => {
    const controller = new AbortController();
    requestJson<unknown>(bootstrap.rootPath, '/v2/commerce/channel-accounts?platform=tiktok&view=management&limit=200', { signal: controller.signal })
      .then(({ data }) => {
        if (!controller.signal.aborted) setShops({ loading: false, options: decodeShopOptions(data) });
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setShops({ loading: false, error: errorCopy(error) });
      });
    return () => controller.abort();
  }, [bootstrap.rootPath]);

  const shopByPk = new Map((shops.options ?? []).map((shop) => [shop.id, shop]));
  const shopName = (shopPk: number) => displayShopName(shopByPk.get(shopPk), `shopPk ${shopPk}`);
  const devices = list.data ?? [];
  const items = devices.filter(device => shopFilter === 'all'
    || (shopFilter === 'unbound' ? device.shopPk === null : device.shopPk === Number(shopFilter)));
  const bindings = items.filter((device): device is DeviceBinding => device.shopPk !== null);
  const selectedRows = bindings.filter(binding => selected.includes(binding.deviceSerial));
  const actions: DeviceActions = {
    canWrite, pending, onBind: openCreate, onEdit: openEdit, onToggle: openToggle, onDelete: row => openDelete([row]),
    onControl: row => setControl({ deviceSerial: row.deviceSerial, title: deviceName(row) + ' 远程操控' }),
  };
  const emptyMessage = shopFilter === 'all' ? '暂无手机。请将手机接入运行设备助手的电脑，允许 USB 调试后刷新。' : '没有符合当前筛选条件的手机。';
  function selectBinding(serial: string, checked: boolean) {
    setSelected(previous => checked ? [...previous, serial] : previous.filter(s => s !== serial));
  }
  function openCreate(deviceSerial?: string) {
    if (!canWrite || pending) return;
    requestId.current = crypto.randomUUID();
    setFieldErrors({});
    setDialog({ kind: 'create', deviceSerial });
  }
  function openEdit(binding: DeviceBinding) {
    if (!canWrite || pending) return;
    requestId.current = crypto.randomUUID();
    setFieldErrors({});
    setDialog({ kind: 'edit', binding });
  }
  function openToggle(binding: DeviceBinding) {
    if (!canWrite || pending) return;
    requestId.current = crypto.randomUUID();
    setToggle(binding);
  }
  function openDelete(targets: DeviceBinding[]) {
    if (!canWrite || pending || targets.length === 0) return;
    requestId.current = crypto.randomUUID();
    setDeleteTargets(targets);
  }
  function closeDialog() {
    if (pending) return;
    setDialog(undefined);
    setToggle(undefined);
    setDeleteTargets(undefined);
  }

  function failureFieldErrors(error: unknown): Record<string, string> {
    if (!(error instanceof ApiError)) return {};
    const detail = error.detail;
    const code = typeof detail === 'object' && detail !== null && !Array.isArray(detail)
      ? (detail as Record<string, unknown>).code : undefined;
    switch (code) {
      case 'DEVICE_SERIAL_INVALID': return { deviceSerial: '设备序列号格式无效' };
      case 'INVALID_SHOP': return { shopPk: '店铺参数无效' };
      case 'SHOP_NOT_FOUND': return { shopPk: '店铺不存在，请刷新后重选' };
      case 'INVALID_MACHINE_INDEX': return { machineIndex: '机号为不小于 1 的整数' };
      case 'MACHINE_INDEX_TAKEN': return { machineIndex: '该店铺下此机号已被占用' };
      default: return {};
    }
  }

  async function submit(path: string, body: Record<string, unknown>, successTitle: string) {
    setPending(true);
    setFieldErrors({});
    try {
      await requestJson<unknown>(bootstrap.rootPath, path, { method: 'PUT', body: JSON.stringify(body) });
      if (!mounted.current) return;
      notify.success(successTitle);
      setDialog(undefined);
      setToggle(undefined);
      setRefresh((value) => value + 1);
    } catch (error: unknown) {
      if (!mounted.current) return;
      const fields = failureFieldErrors(error);
      setFieldErrors(fields);
      const uncertain = isNetworkError(error) || (error instanceof ApiError && error.status >= 500);
      if (error instanceof ApiError && error.status === 409 && Object.keys(fields).length === 0) {
        setRefresh((value) => value + 1);
      }
      if (Object.keys(fields).length === 0) notify.failure('操作未完成', errorCopy(error), { uncertain });
    } finally {
      if (mounted.current) setPending(false);
    }
  }

  async function save(draft: Draft) {
    if (!dialog || pending) return;
    const editing = dialog.kind === 'edit';
    const errors = validate(draft, editing);
    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      return;
    }
    const serial = editing ? dialog.binding.deviceSerial : draft.deviceSerial.trim();
    await submit(`/v2/daily-video/device-bindings/${encodeURIComponent(serial)}`, {
      requestId: requestId.current,
      shopPk: Number(draft.shopPk),
      machineLabel: draft.machineLabel.trim(),
      machineIndex: Number(draft.machineIndex),
      enabled: editing ? dialog.binding.enabled : true,
      expectedVersion: editing ? dialog.binding.rowVersion : 0,
    }, editing ? '绑定已更新' : '绑定已创建');
  }

  async function confirmToggle() {
    if (!toggle || pending) return;
    await submit(`/v2/daily-video/device-bindings/${encodeURIComponent(toggle.deviceSerial)}`, {
      requestId: requestId.current,
      shopPk: toggle.shopPk,
      machineLabel: toggle.machineLabel,
      machineIndex: toggle.machineIndex,
      enabled: !toggle.enabled,
      expectedVersion: toggle.rowVersion,
    }, toggle.enabled ? '发布绑定已停用' : '发布绑定已启用');
  }

  async function confirmDelete() {
    if (!deleteTargets || pending) return;
    const targets = deleteTargets;
    setPending(true);
    try {
      await requestJson<unknown>(bootstrap.rootPath, '/v2/daily-video/device-bindings/batch-delete', {
        method: 'POST',
        body: JSON.stringify({
          requestId: requestId.current,
          items: targets.map((binding) => ({ deviceSerial: binding.deviceSerial, expectedVersion: binding.rowVersion })),
        }),
      });
      if (!mounted.current) return;
      notify.success(`已删除 ${targets.length} 条设备绑定`);
      setDeleteTargets(undefined);
      setSelected([]);
      setRefresh((value) => value + 1);
    } catch (error: unknown) {
      if (!mounted.current) return;
      const uncertain = isNetworkError(error) || (error instanceof ApiError && error.status >= 500);
      notify.failure('删除未完成', errorCopy(error), { uncertain });
      if (error instanceof ApiError && (error.status === 404 || error.status === 409)) {
        setRefresh((value) => value + 1);
      }
    } finally {
      if (mounted.current) setPending(false);
    }
  }

  const tabs = bootstrap.roleCapabilities?.admin && <nav aria-label="设备管理" className="flex flex-wrap gap-2">
    <Button variant={agentsOpen ? 'secondary' : 'primary'} onPress={() => showAgents(false)}>设备绑定</Button>
    <Button variant={agentsOpen ? 'primary' : 'secondary'} onPress={() => showAgents(true)}>客户机</Button>
  </nav>;
  if (agentsOpen && bootstrap.roleCapabilities?.admin) return <div className="erp-page">
    <PageIntro eyebrow="DAILY VIDEO" title="客户机管理" description="配对设备助手，检查主机健康与设备归属。" />
    {tabs}
    <AgentsPanel editConfig={bootstrap.pageCapabilities?.runtimeConfigs === true} root={bootstrap.rootPath} changed={() => list.retry()} />
  </div>;
  return <div className="erp-page">
    <PageIntro eyebrow="DAILY VIDEO" title="设备绑定管理" description="设备助手接入手机后即可远控。只有发视频时才需要绑定店铺，停用发布绑定不影响助手远控。">
      <div className="erp-device-intro-actions grid w-full grid-cols-2 gap-2 sm:flex sm:w-auto">
        <Button variant="secondary" className="h-11 w-full sm:w-auto" isDisabled={list.loading} onPress={() => list.retry()}>刷新</Button>
        <Button className="h-11 w-full sm:w-auto" isDisabled={!canWrite || pending} onPress={() => openCreate()}>新增绑定</Button>
      </div>
    </PageIntro>
    {tabs}
    <div className="erp-filter-row">
      <Select fullWidth selectedKey={shopFilter} onSelectionChange={(key) => setShopFilter(key == null ? 'all' : String(key))} className="w-full max-w-full sm:w-72">
        <Label>店铺筛选</Label>
        <Select.Trigger className="h-11"><Select.Value /><Select.Indicator /></Select.Trigger>
        <Select.Popover><ListBox>
          <ListBox.Item key="all" id="all" textValue="全部设备">全部设备<ListBox.ItemIndicator /></ListBox.Item>
          <ListBox.Item key="unbound" id="unbound" textValue="未绑定店铺">未绑定店铺<ListBox.ItemIndicator /></ListBox.Item>
          {(shops.options ?? []).map((shop) => <ListBox.Item key={shop.id} id={String(shop.id)} textValue={displayShopName(shop, shop.shop_id)}>{displayShopName(shop, shop.shop_id)}<ListBox.ItemIndicator /></ListBox.Item>)}
        </ListBox></Select.Popover>
      </Select>
      <p className="erp-table-meta">共 {items.length} 台 · 在线 {items.filter(d => d.online).length} 台 · 可远控 {items.filter(d => canWrite && d.canControl).length} 台</p>
    </div>
    {!canWrite && <p className="erp-table-meta">当前为只读权限，远程操控和修改绑定需要写入权限。</p>}
    {bindings.length > 0 && <div className={selectedRows.length ? undefined : 'hidden md:block'}><div className="erp-toolbar">
      <p role="status">已选 {selectedRows.length} 条</p>
      <Button variant="danger" className="h-11" isDisabled={!canWrite || pending || selectedRows.length === 0} onPress={() => openDelete(selectedRows)}>批量删除</Button>
    </div></div>}
    <ReadToast loading={pending} title="正在更新设备绑定…" />
    <ReadToast loading={shops.loading} title="正在读取店铺…" />
    <ReadToast title="店铺列表读取失败" error={shops.error && `${shops.error} 绑定列表仍可查看，新增与改绑需要店铺列表。`} />
    <section aria-label="设备绑定列表" aria-busy={list.loading}>
      <ReadToast title="列表读取失败" error={list.error} retry={() => list.retry()} retryLabel="重试" />
      <ReadToast loading={list.loading && !list.background} title="正在读取设备绑定…" />
      {list.data && <>
        <div className="grid gap-3 md:hidden">
          {items.length === 0 && <p className="erp-table-empty">{emptyMessage}</p>}
          {items.map(device => <DeviceCard key={device.deviceSerial} device={device} shopName={shopName} actions={actions}
            selected={selected.includes(device.deviceSerial)}
            onSelect={checked => selectBinding(device.deviceSerial, checked)} />)}
        </div>
        <div className="hidden md:block">
          <VirtualizedTable variant="secondary" className="erp-table" aria-label="设备绑定列表" contentClassName="erp-table-content min-w-[61rem]" scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': '设备绑定表格', tabIndex: 0 }}><Table.Header className="erp-table-head">
        {columns.map(([name, width]) =>
          <Table.Column className="erp-table-column" key={name} isRowHeader={name === '手机'} minWidth={width}>{name === '选择'
            ? <Checkbox slot={null} aria-label="选择全部设备绑定" isDisabled={!bindings.length} isSelected={bindings.length > 0 && selectedRows.length === bindings.length}
                onChange={(checked) => setSelected(checked ? bindings.map(binding => binding.deviceSerial) : [])}>
                <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
              </Checkbox>
            : name}</Table.Column>)}
      </Table.Header><Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">{emptyMessage}</div>}>{items.map(device => <Table.Row className="erp-table-row" key={device.deviceSerial} id={device.deviceSerial}>
        <Table.Cell className="erp-table-cell" focusMode={device.shopPk === null ? 'cell' : 'child'}>
          {device.shopPk !== null && <Checkbox slot={null} aria-label={`选择设备绑定 ${device.deviceSerial}`} isSelected={selected.includes(device.deviceSerial)}
            onChange={checked => selectBinding(device.deviceSerial, checked)}>
            <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
          </Checkbox>}
        </Table.Cell>
        <Table.Cell className="erp-table-cell">
          <p className="erp-table-primary">{device.shopPk === null ? '助手接入的手机' : device.machineIndex + ' 号机 · ' + device.machineLabel}</p>
          <p className="erp-table-id">{device.deviceSerial}</p>
        </Table.Cell>
        <Table.Cell className="erp-table-cell"><PresenceChip binding={device} /><Readiness binding={device} /><ControlReason binding={device} /></Table.Cell>
        <Table.Cell className="erp-table-cell" focusMode="child"><Actions actions={actions} device={device} /></Table.Cell>
        <Table.Cell className="erp-table-cell">
          <PublishStatus device={device} />
          {device.shopPk === null ? <p className="erp-table-meta">仅发视频需绑定</p> : <>
            <p className="font-medium">{shopName(device.shopPk)}</p>
            <p className="erp-table-meta">更新 {localTime(device.updatedAt)}</p>
          </>}
        </Table.Cell>
      </Table.Row>)}</Table.Body></VirtualizedTable>
        </div>
      </>}
    </section>
    <Modal.Backdrop isOpen={dialog !== undefined} isDismissable={!pending} isKeyboardDismissDisabled={pending} onOpenChange={(isOpen) => { if (!isOpen) closeDialog(); }}><Modal.Container size="lg" scroll="inside"><Modal.Dialog>
      <Modal.CloseTrigger aria-label="关闭绑定表单" isDisabled={pending} />
      <Modal.Header><Modal.Heading>{dialog?.kind === 'edit' ? '编辑设备绑定' : '新增设备绑定'}</Modal.Heading></Modal.Header>
      <Modal.Body className="space-y-4">{dialog && <BindingForm key={dialog.kind === 'edit' ? dialog.binding.deviceSerial : 'create'} dialog={dialog} shops={shops.options ?? []} pending={pending} errors={fieldErrors}
        onFieldEdit={(field) => setFieldErrors((previous) => { const next = { ...previous }; delete next[field]; return next; })}
        onSubmit={(draft) => { void save(draft); }} onCancel={closeDialog} />}</Modal.Body>
    </Modal.Dialog></Modal.Container></Modal.Backdrop>
    <Modal.Backdrop isOpen={toggle !== undefined} isDismissable={!pending} isKeyboardDismissDisabled={pending} onOpenChange={(isOpen) => { if (!isOpen) closeDialog(); }}><Modal.Container size="sm"><Modal.Dialog>
      <Modal.Header><Modal.Heading>{toggle?.enabled ? '停用这台设备的发布绑定？' : '启用这台设备的发布绑定？'}</Modal.Heading></Modal.Header>
      <Modal.Body className="space-y-3">{toggle && <>
        <p>{toggle.enabled
          ? `停用后，${shopName(toggle.shopPk)} 的每日发布任务不会再分发到 ${toggle.machineIndex} 号机（${toggle.machineLabel}）。绑定记录保留，可随时重新启用。`
          : `启用后，${shopName(toggle.shopPk)} 的每日发布任务可继续分发到 ${toggle.machineIndex} 号机（${toggle.machineLabel}）。`}</p>
        {toggle.transport === 'agent-stream-v1' && <p>设备助手仍可远控这台手机。</p>}
        <p className="erp-table-meta">设备序列号 {toggle.deviceSerial}</p>
      </>}</Modal.Body>
      <Modal.Footer>
        <Button variant="secondary" isDisabled={pending} onPress={closeDialog}>取消</Button>
        <Button variant={toggle?.enabled ? 'danger' : 'primary'} isDisabled={pending} onPress={() => { void confirmToggle(); }}>{toggle?.enabled ? '确认停用' : '确认启用'}</Button>
      </Modal.Footer>
    </Modal.Dialog></Modal.Container></Modal.Backdrop>
    <Modal.Backdrop isOpen={deleteTargets !== undefined} isDismissable={!pending} isKeyboardDismissDisabled={pending} onOpenChange={(isOpen) => { if (!isOpen) closeDialog(); }}><Modal.Container size="sm"><Modal.Dialog>
      <Modal.Header><Modal.Heading>确认删除 {deleteTargets?.length ?? 0} 台设备绑定？</Modal.Heading></Modal.Header>
      <Modal.Body className="space-y-3">{deleteTargets && <>
        <p>删除为软删除，保留绑定与审计记录，停止向这些设备分发发布任务并释放店铺机号。助手接入的手机仍可在未绑定列表中远控。</p>
        <ul className="space-y-1 break-all">{deleteTargets.map((binding) => <li key={binding.deviceSerial}>
          {binding.machineIndex} 号机 · {binding.machineLabel} · {binding.deviceSerial} · {shopName(binding.shopPk)}
        </li>)}</ul>
      </>}</Modal.Body>
      <Modal.Footer>
        <Button variant="secondary" isDisabled={pending} onPress={closeDialog}>取消</Button>
        <Button variant="danger" isDisabled={pending} onPress={() => { void confirmDelete(); }}>确认删除</Button>
      </Modal.Footer>
    </Modal.Dialog></Modal.Container></Modal.Backdrop>
    <DeviceControlDialog rootPath={bootstrap.rootPath} open={control !== undefined} target={control ? { deviceSerial: control.deviceSerial } : undefined} title={control?.title} onClose={() => setControl(undefined)} />
  </div>;
}

function BindingForm({ dialog, shops, pending, errors, onSubmit, onCancel, onFieldEdit }: {
  dialog: Dialog; shops: ShopOption[]; pending: boolean; errors: Record<string, string>;
  onSubmit: (draft: Draft) => void; onCancel: () => void; onFieldEdit: (field: FieldKey) => void;
}) {
  const editing = dialog.kind === 'edit' ? dialog.binding : undefined;
  const serial = dialog.kind === 'edit' ? dialog.binding.deviceSerial : dialog.deviceSerial;
  const [draft, setDraft] = useState<Draft>({
    deviceSerial: serial ?? '',
    shopPk: editing ? String(editing.shopPk) : '',
    machineLabel: editing?.machineLabel ?? '',
    machineIndex: editing ? String(editing.machineIndex) : '',
  });
  const options = editing && !shops.some((shop) => shop.id === editing.shopPk)
    ? [...shops, { id: editing.shopPk, shop_id: '', account_name: null, shop_alias: null }]
    : shops;
  const edit = (field: FieldKey, value: string) => {
    onFieldEdit(field);
    setDraft((previous) => ({ ...previous, [field]: value }));
  };
  const errorText = Object.values(errors).filter(Boolean).join('；');
  return <form aria-label="设备绑定表单" className="erp-device-form space-y-4" onSubmit={(event) => { event.preventDefault(); if (!pending) onSubmit(draft); }}>
    <NoticeToast source="device-binding-validation" title={errorText ? '请检查设备绑定' : ''} description={errorText} tone="warning" timeout={0} />
    <TextField className="min-w-0" name="deviceSerial" value={draft.deviceSerial} isRequired isReadOnly={serial !== undefined} isDisabled={pending} isInvalid={Boolean(errors.deviceSerial)} onChange={(value) => edit('deviceSerial', value)}>
      <Label>{fieldLabels.deviceSerial}</Label>
      <Input fullWidth className="h-11" autoComplete="off" maxLength={64} placeholder="例如 73d44fe9" />
    </TextField>
    <Select fullWidth selectedKey={draft.shopPk || null} isDisabled={pending} isInvalid={Boolean(errors.shopPk)} onSelectionChange={(key) => edit('shopPk', key == null ? '' : String(key))}>
      <Label>{fieldLabels.shopPk}</Label>
      <Select.Trigger className="h-11"><Select.Value /><Select.Indicator /></Select.Trigger>
      <Select.Popover><ListBox>{options.map((shop) => <ListBox.Item key={shop.id} id={String(shop.id)} textValue={displayShopName(shop, `shopPk ${shop.id}`)}>{displayShopName(shop, `shopPk ${shop.id}`)}<ListBox.ItemIndicator /></ListBox.Item>)}</ListBox></Select.Popover>
    </Select>
    <TextField className="min-w-0" name="machineLabel" value={draft.machineLabel} isRequired isDisabled={pending} isInvalid={Boolean(errors.machineLabel)} onChange={(value) => edit('machineLabel', value)}>
      <Label>{fieldLabels.machineLabel}</Label>
      <Input fullWidth className="h-11" autoComplete="off" maxLength={100} placeholder="例如 4店-1号机" />
    </TextField>
    <TextField className="min-w-0" name="machineIndex" value={draft.machineIndex} isRequired isDisabled={pending} isInvalid={Boolean(errors.machineIndex)} onChange={(value) => edit('machineIndex', value)}>
      <Label>{fieldLabels.machineIndex}</Label>
      <Input fullWidth className="h-11" autoComplete="off" inputMode="numeric" placeholder="同一店铺内唯一，从 1 开始" />
    </TextField>
    {editing === undefined && <p className="erp-table-meta">保存后默认启用视频发布绑定，设备序列号不可修改。</p>}
    <div className="flex flex-wrap gap-3">
      <Button type="button" variant="secondary" className="h-11" isDisabled={pending} onPress={onCancel}>取消</Button>
      <Button type="submit" className="h-11" isDisabled={pending}>保存</Button>
    </div>
  </form>;
}

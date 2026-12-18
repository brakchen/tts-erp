import AgentsPanel from './AgentsPanel';
import { ReadToast } from '../../shared/read-toast';
import { displayShopName } from '../../shared/shop-name';
import DeviceControlDialog from '../../shared/device-control/DeviceControlDialog';
import PageIntro from '../../shared/PageIntro';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Chip, FieldError, Input, Label, ListBox, Modal, Select, Table, TextField } from '@heroui/react';
import { ApiError, requestJson } from '../../shared/api/client';
import { errorCopy, isNetworkError } from '../../shared/api/error-copy';
import type { PageProps } from '../../shared/contracts';
import { useOperationToast } from '../../shared/operation-toast';
import { useRealtimeRead } from '../../shared/realtime';
import { decodeBindingList, decodeShopOptions, type DeviceBinding, type ShopOption } from './contracts';

interface Draft { deviceSerial: string; shopPk: string; machineLabel: string; machineIndex: string }
type Dialog = { kind: 'create' } | { kind: 'edit'; binding: DeviceBinding };
type FieldKey = keyof Draft;

const SERIAL_PATTERN = /^[A-Za-z0-9]{4,64}$/;
const fieldLabels: Record<FieldKey, string> = {
  deviceSerial: '设备序列号', shopPk: '绑定店铺', machineLabel: '机号标签', machineIndex: '机号',
};

function localTime(value: string) {
  const time = new Date(value);
  return Number.isFinite(time.getTime()) ? time.toLocaleString('zh-CN') : value;
}

function Readiness({binding}: {binding: DeviceBinding}) {
  const labels: Record<string, string> = {DEVICE_BRIDGE_NOT_CONFIGURED: '远控未配置', OCCUPIED: '设备被占用',
    OFFLINE: '设备离线', DISABLED: '已停用', leased: '执行占用', quarantined: '隔离中', remote: '远控中', idle: '空闲',
    precheck_device: '账号预检', publish_one: '发布视频', verify_submission: '作品核验',
    closeout_device: '设备收尾', verify_human_resolution: '人工复查'};
  const state = binding.currentOperation || binding.resourceState;
  return <div className="erp-table-meta space-y-1">
    <p>{binding.connectionHost || '主机未上报'} · {state ? labels[state] ?? state : '占用未知'}</p>
    <p>{binding.publishAuthorized ? '发布已授权，仍需预检' : '无发布授权'}</p>
    {binding.canControl && <p>可申请远控</p>}
    {binding.lastSeenAt && <p>最近上报 {localTime(binding.lastSeenAt)}</p>}
  </div>;
}

const reasons: Record<string, string> = {
  INVENTORY_BUSY: '每日发布占用，等待安全交还', DEVICE_BUSY: '自动任务占用，可申请强抢', DEVICE_CONTROL_OCCUPIED: '有人操控，可申请强抢',
  NO_PERMISSION: '无远控权限', BINDING_DISABLED: '绑定已停用', ROUTE_PENDING: '等待设备归属同步',
  ROUTE_CONFLICT: '归属冲突', HOST_OFFLINE: '主机离线', SCAN_FAILED: '扫描失败',
  DEVICE_UNAUTHORIZED: '设备未授权', DEVICE_OFFLINE: '设备离线', POLICY_PENDING: '等待策略生效',
  POLICY_DISABLED: '策略已禁用', LOCAL_PAUSED: '本机暂停', CHANNEL_OFFLINE: '通道离线',
};
function ControlReason({ binding }: { binding: DeviceBinding }) {
  return binding.canControl === false
    ? <small className="block">{reasons[binding.controlReason ?? ''] ?? '当前不可远控'}</small> : null;
}
function PresenceChip({ binding }: { binding: DeviceBinding }) {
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

function DeviceBindingCard({ binding, canWrite, canControl, pending, selected, shopName, onSelect, onControl, onEdit, onToggle, onDelete }: {
  binding: DeviceBinding; canWrite: boolean; canControl: boolean; pending: boolean; selected: boolean;
  shopName: (shopPk: number) => string;
  onSelect: (selected: boolean) => void;
  onControl: (binding: DeviceBinding) => void;
  onEdit: (binding: DeviceBinding) => void;
  onToggle: (binding: DeviceBinding) => void;
  onDelete: (binding: DeviceBinding) => void;
}) {
  return <article aria-label={`${binding.machineIndex} 号机 ${binding.machineLabel}`} className="min-w-0 space-y-4 rounded-xl border border-default p-4">
    <div className="flex items-start justify-between gap-3">
      <div className="flex min-w-0 items-start gap-2">
        <Checkbox slot={null} aria-label={`选择设备绑定 ${binding.deviceSerial}`} isSelected={selected} onChange={onSelect}>
          <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
        </Checkbox>
        <div className="min-w-0">
          <p className="erp-table-primary">{binding.machineIndex} 号机</p>
          <p className="erp-table-meta break-words">{binding.machineLabel}</p>
        </div>
      </div>
      <div className="flex flex-wrap justify-end gap-2">
        <Chip size="sm" variant="soft" color={binding.enabled ? 'success' : 'default'}>{binding.enabled ? '启用中' : '已停用'}</Chip>
        <PresenceChip binding={binding} /><ControlReason binding={binding} />
      </div>
    </div>
    <dl className="grid grid-cols-1 gap-3 text-sm">
      <div className="min-w-0"><dt className="text-xs text-muted">设备序列号</dt><dd className="erp-table-id break-all">{binding.deviceSerial}</dd></div>
      <div className="min-w-0"><dt className="text-xs text-muted">店铺</dt><dd className="break-words">{shopName(binding.shopPk)}<span className="erp-table-meta"> · shopPk {binding.shopPk}</span></dd></div>
      <div className="min-w-0"><dt className="text-xs text-muted">最近更新</dt><dd className="erp-table-meta">{localTime(binding.updatedAt)}</dd></div>
      <div><dt className="text-xs text-muted">当前能力</dt><dd><Readiness binding={binding} /></dd></div>
    </dl>
    <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
      <Button variant="secondary" className="h-11 w-full" isDisabled={!canWrite || !canControl || pending || !binding.enabled || (!binding.canControl && !binding.canForce)} onPress={() => onControl(binding)}>远程操控</Button>
      <Button variant="secondary" className="h-11 w-full" isDisabled={!canWrite || pending} onPress={() => onEdit(binding)}>编辑</Button>
      <Button variant={binding.enabled ? 'danger' : 'secondary'} className="h-11 w-full" isDisabled={!canWrite || pending} onPress={() => onToggle(binding)}>{binding.enabled ? '停用解绑' : '重新启用'}</Button>
      <Button variant="danger" className="h-11 w-full" isDisabled={!canWrite || pending} onPress={() => onDelete(binding)}>删除</Button>
    </div>
  </article>;
}

export default function DailyVideoDevices({ bootstrap }: PageProps) {
  const [agentsOpen, showAgents] = useState(false);
  const canWrite = bootstrap.roleCapabilities?.readwrite === true;
  const canControl = bootstrap.navigation.some((item) => item.id === 'daily-video');
  const [refresh, setRefresh] = useState(0);
  const list = useRealtimeRead<DeviceBinding[]>({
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
  const [dialogError, setDialogError] = useState<string>();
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
  const items = (list.data ?? []).filter((binding) => shopFilter === 'all' || binding.shopPk === Number(shopFilter));
  const selectedRows = items.filter((binding) => selected.includes(binding.deviceSerial));

  function openCreate() {
    if (!canWrite || pending) return;
    requestId.current = crypto.randomUUID();
    setFieldErrors({});
    setDialogError(undefined);
    setDialog({ kind: 'create' });
  }
  function openEdit(binding: DeviceBinding) {
    if (!canWrite || pending) return;
    requestId.current = crypto.randomUUID();
    setFieldErrors({});
    setDialogError(undefined);
    setDialog({ kind: 'edit', binding });
  }
  function openToggle(binding: DeviceBinding) {
    if (!canWrite || pending) return;
    requestId.current = crypto.randomUUID();
    setDialogError(undefined);
    setToggle(binding);
  }
  function openDelete(targets: DeviceBinding[]) {
    if (!canWrite || pending || targets.length === 0) return;
    requestId.current = crypto.randomUUID();
    setDialogError(undefined);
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
    setDialogError(undefined);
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
        setDialogError(errorCopy(error));
        setRefresh((value) => value + 1);
      } else if (Object.keys(fields).length === 0) {
        setDialogError(errorCopy(error));
      }
      notify.failure('操作未完成', errorCopy(error), { uncertain });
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
    }, toggle.enabled ? '设备已停用解绑' : '设备已重新启用');
  }

  async function confirmDelete() {
    if (!deleteTargets || pending) return;
    const targets = deleteTargets;
    setPending(true);
    setDialogError(undefined);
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
      setDialogError(errorCopy(error));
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
    <AgentsPanel editConfig={bootstrap.pageCapabilities?.runtimeConfigs === true} root={bootstrap.rootPath} shops={shops.options ?? []} changed={() => list.retry()} />
  </div>;
  return <div className="erp-page">
    <PageIntro eyebrow="DAILY VIDEO" title="设备绑定管理" description="维护每日发布任务使用的店铺与设备序列号绑定。停用即解绑，绑定记录保留用于审计；删除为软删除，会从列表隐藏并释放机号。">
      <div className="erp-device-intro-actions flex w-full flex-col gap-2 sm:w-auto sm:flex-row">
        <Button variant="secondary" className="h-11 w-full sm:w-auto" isDisabled={list.loading} onPress={() => list.retry()}>刷新</Button>
        <Button className="h-11 w-full sm:w-auto" isDisabled={!canWrite || pending} onPress={openCreate}>新增绑定</Button>
      </div>
    </PageIntro>
    {tabs}
    <div className="erp-filters erp-device-filters">
      <Select fullWidth selectedKey={shopFilter} onSelectionChange={(key) => setShopFilter(key == null ? 'all' : String(key))} className="w-full max-w-full sm:w-72">
        <Label>店铺筛选</Label>
        <Select.Trigger className="h-11"><Select.Value /><Select.Indicator /></Select.Trigger>
        <Select.Popover><ListBox>
          <ListBox.Item key="all" id="all" textValue="全部店铺">全部店铺<ListBox.ItemIndicator /></ListBox.Item>
          {(shops.options ?? []).map((shop) => <ListBox.Item key={shop.id} id={String(shop.id)} textValue={displayShopName(shop, shop.shop_id)}>{displayShopName(shop, shop.shop_id)}<ListBox.ItemIndicator /></ListBox.Item>)}
        </ListBox></Select.Popover>
      </Select>
    </div>
    {!canWrite && <p className="erp-table-meta">当前为只读权限，绑定的新增、调整与启停需要写入权限。</p>}
    {canWrite && !canControl && <p className="erp-table-meta">远程操控需要「每日发布」页面权限，请联系管理员授权。</p>}
    <div className="erp-toolbar">
      <p role="status">已选 {selectedRows.length} 条</p>
      <Button variant="danger" className="h-11" isDisabled={!canWrite || pending || selectedRows.length === 0} onPress={() => openDelete(selectedRows)}>批量删除</Button>
    </div>
    <ReadToast loading={pending} title="正在更新设备绑定…" />
    <ReadToast loading={shops.loading} title="正在读取店铺…" />
    <ReadToast title="店铺列表读取失败" error={shops.error && `${shops.error} 绑定列表仍可查看，新增与改绑需要店铺列表。`} />
    <section aria-label="设备绑定列表" aria-busy={list.loading}>
      <ReadToast title="列表读取失败" error={list.error} retry={() => list.retry()} retryLabel="重试" />
      <ReadToast loading={list.loading && !list.background} title="正在读取设备绑定…" />
      {list.data && <>
        <div className="grid gap-3 md:hidden">
          {items.length === 0 && <p className="erp-table-empty">暂无设备绑定。点击「新增绑定」登记发布设备。</p>}
          {items.map((binding) => <DeviceBindingCard key={binding.deviceSerial} binding={binding} canWrite={canWrite} canControl={canControl} pending={pending} shopName={shopName}
            selected={selected.includes(binding.deviceSerial)}
            onSelect={(checked) => setSelected((previous) => checked ? [...previous, binding.deviceSerial] : previous.filter((serial) => serial !== binding.deviceSerial))}
            onControl={(row) => setControl({ deviceSerial: row.deviceSerial, title: `${row.machineIndex} 号机 ${row.machineLabel} 远程操控` })}
            onEdit={openEdit} onToggle={openToggle} onDelete={(row) => openDelete([row])} />)}
        </div>
        <div className="hidden md:block">
          <VirtualizedTable variant="secondary" className="erp-table" aria-label="设备绑定列表" contentClassName="erp-table-content min-w-[76rem]" scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': '设备绑定表格', tabIndex: 0 }}><Table.Header className="erp-table-head">
        {['选择', '机号', '设备序列号', '店铺', '状态', '在线', '最近更新', '操作'].map((name) => <Table.Column className="erp-table-column" key={name} isRowHeader={name === '机号'} minWidth={({ 选择: 56, 机号: 92, 设备序列号: 100, 店铺: 188, 状态: 88, 在线: 212, 最近更新: 152, 操作: 316 } as Record<string, number>)[name]}>{name === '选择'
          ? <Checkbox slot={null} aria-label="选择全部设备绑定" isSelected={items.length > 0 && selectedRows.length === items.length}
              onChange={(checked) => setSelected(checked ? items.map((binding) => binding.deviceSerial) : [])}>
              <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
            </Checkbox>
          : name}</Table.Column>)}
      </Table.Header><Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">暂无设备绑定。点击右上角「新增绑定」登记发布设备。</div>}>{items.map((binding) => <Table.Row className="erp-table-row" key={binding.deviceSerial} id={binding.deviceSerial}>
        <Table.Cell className="erp-table-cell" focusMode="child">
          <Checkbox slot={null} aria-label={`选择设备绑定 ${binding.deviceSerial}`} isSelected={selected.includes(binding.deviceSerial)}
            onChange={(checked) => setSelected((previous) => checked ? [...previous, binding.deviceSerial] : previous.filter((serial) => serial !== binding.deviceSerial))}>
            <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
          </Checkbox>
        </Table.Cell>
        <Table.Cell className="erp-table-cell"><p className="erp-table-primary">{binding.machineIndex} 号机</p><p className="erp-table-meta">{binding.machineLabel}</p></Table.Cell>
        <Table.Cell className="erp-table-cell"><p className="erp-table-id">{binding.deviceSerial}</p></Table.Cell>
        <Table.Cell className="erp-table-cell"><p className="font-medium">{shopName(binding.shopPk)}</p><p className="erp-table-meta">shopPk {binding.shopPk}</p></Table.Cell>
        <Table.Cell className="erp-table-cell"><Chip size="sm" variant="soft" color={binding.enabled ? 'success' : 'default'}>{binding.enabled ? '启用中' : '已停用'}</Chip></Table.Cell>
        <Table.Cell className="erp-table-cell"><PresenceChip binding={binding} /><Readiness binding={binding} /><ControlReason binding={binding} /></Table.Cell>
        <Table.Cell className="erp-table-cell"><p className="erp-table-meta">{localTime(binding.updatedAt)}</p></Table.Cell>
        <Table.Cell className="erp-table-cell" focusMode="child"><div className="flex flex-wrap gap-2">
          <Button variant="secondary" size="sm" isDisabled={!canWrite || !canControl || pending || !binding.enabled || (!binding.canControl && !binding.canForce)} onPress={() => setControl({ deviceSerial: binding.deviceSerial, title: `${binding.machineIndex} 号机 ${binding.machineLabel} 远程操控` })}>远程操控</Button>
          <Button variant="secondary" size="sm" isDisabled={!canWrite || pending} onPress={() => openEdit(binding)}>编辑</Button>
          <Button variant={binding.enabled ? 'danger' : 'secondary'} size="sm" isDisabled={!canWrite || pending} onPress={() => openToggle(binding)}>{binding.enabled ? '停用解绑' : '重新启用'}</Button>
          <Button variant="danger" size="sm" isDisabled={!canWrite || pending} onPress={() => openDelete([binding])}>删除</Button>
        </div></Table.Cell>
      </Table.Row>)}</Table.Body></VirtualizedTable>
        </div>
      </>}
    </section>
    <Modal.Backdrop isOpen={dialog !== undefined} isDismissable={!pending} isKeyboardDismissDisabled={pending} onOpenChange={(isOpen) => { if (!isOpen) closeDialog(); }}><Modal.Container size="lg" scroll="inside"><Modal.Dialog>
      <Modal.CloseTrigger aria-label="关闭绑定表单" isDisabled={pending} />
      <Modal.Header><Modal.Heading>{dialog?.kind === 'edit' ? '编辑设备绑定' : '新增设备绑定'}</Modal.Heading></Modal.Header>
      <Modal.Body className="space-y-4">{dialog && <BindingForm key={dialog.kind === 'edit' ? dialog.binding.deviceSerial : 'create'} dialog={dialog} shops={shops.options ?? []} pending={pending} errors={fieldErrors} error={dialogError}
        onFieldEdit={(field) => setFieldErrors((previous) => { const next = { ...previous }; delete next[field]; return next; })}
        onSubmit={(draft) => { void save(draft); }} onCancel={closeDialog} />}</Modal.Body>
    </Modal.Dialog></Modal.Container></Modal.Backdrop>
    <Modal.Backdrop isOpen={toggle !== undefined} isDismissable={!pending} isKeyboardDismissDisabled={pending} onOpenChange={(isOpen) => { if (!isOpen) closeDialog(); }}><Modal.Container size="sm"><Modal.Dialog>
      <Modal.Header><Modal.Heading>{toggle?.enabled ? '停用并解绑这台设备？' : '重新启用这台设备？'}</Modal.Heading></Modal.Header>
      <Modal.Body className="space-y-3">{toggle && <>
        <p>{toggle.enabled
          ? `停用后，${shopName(toggle.shopPk)} 的每日发布任务不会再分发到 ${toggle.machineIndex} 号机（${toggle.machineLabel}）。绑定记录保留，可随时重新启用。`
          : `启用后，${shopName(toggle.shopPk)} 的每日发布任务可继续分发到 ${toggle.machineIndex} 号机（${toggle.machineLabel}）。`}</p>
        <p className="erp-table-meta">设备序列号 {toggle.deviceSerial}</p>
        {dialogError && <Alert status="danger"><Alert.Content><Alert.Title>操作未完成</Alert.Title><Alert.Description>{dialogError}</Alert.Description></Alert.Content></Alert>}
      </>}</Modal.Body>
      <Modal.Footer>
        <Button variant="secondary" isDisabled={pending} onPress={closeDialog}>取消</Button>
        <Button variant={toggle?.enabled ? 'danger' : 'primary'} isDisabled={pending} onPress={() => { void confirmToggle(); }}>{toggle?.enabled ? '确认停用' : '确认启用'}</Button>
      </Modal.Footer>
    </Modal.Dialog></Modal.Container></Modal.Backdrop>
    <Modal.Backdrop isOpen={deleteTargets !== undefined} isDismissable={!pending} isKeyboardDismissDisabled={pending} onOpenChange={(isOpen) => { if (!isOpen) closeDialog(); }}><Modal.Container size="sm"><Modal.Dialog>
      <Modal.Header><Modal.Heading>确认删除 {deleteTargets?.length ?? 0} 台设备绑定？</Modal.Heading></Modal.Header>
      <Modal.Body className="space-y-3">{deleteTargets && <>
        <p>删除为软删除：绑定记录与审计事件保留，但会立即从列表隐藏，每日发布任务不再分发到这些设备；该店铺的机号可被其他设备重新使用。</p>
        <ul className="space-y-1 break-all">{deleteTargets.map((binding) => <li key={binding.deviceSerial}>
          {binding.machineIndex} 号机 · {binding.machineLabel} · {binding.deviceSerial} · {shopName(binding.shopPk)}
        </li>)}</ul>
        {dialogError && <Alert status="danger"><Alert.Content><Alert.Title>删除未完成</Alert.Title><Alert.Description>{dialogError}</Alert.Description></Alert.Content></Alert>}
      </>}</Modal.Body>
      <Modal.Footer>
        <Button variant="secondary" isDisabled={pending} onPress={closeDialog}>取消</Button>
        <Button variant="danger" isDisabled={pending} onPress={() => { void confirmDelete(); }}>确认删除</Button>
      </Modal.Footer>
    </Modal.Dialog></Modal.Container></Modal.Backdrop>
    <DeviceControlDialog rootPath={bootstrap.rootPath} open={control !== undefined} target={control ? { deviceSerial: control.deviceSerial } : undefined} title={control?.title} onClose={() => setControl(undefined)} />
  </div>;
}

function BindingForm({ dialog, shops, pending, errors, error, onSubmit, onCancel, onFieldEdit }: {
  dialog: Dialog; shops: ShopOption[]; pending: boolean; errors: Record<string, string>; error?: string;
  onSubmit: (draft: Draft) => void; onCancel: () => void; onFieldEdit: (field: FieldKey) => void;
}) {
  const editing = dialog.kind === 'edit' ? dialog.binding : undefined;
  const [draft, setDraft] = useState<Draft>({
    deviceSerial: editing?.deviceSerial ?? '',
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
  return <form aria-label="设备绑定表单" className="erp-device-form space-y-4" onSubmit={(event) => { event.preventDefault(); if (!pending) onSubmit(draft); }}>
    {error && <Alert status="danger"><Alert.Content><Alert.Title>操作未完成</Alert.Title><Alert.Description>{error}</Alert.Description></Alert.Content></Alert>}
    <TextField className="min-w-0" name="deviceSerial" value={draft.deviceSerial} isRequired isReadOnly={editing !== undefined} isDisabled={pending} isInvalid={Boolean(errors.deviceSerial)} onChange={(value) => edit('deviceSerial', value)}>
      <Label>{fieldLabels.deviceSerial}</Label>
      <Input fullWidth className="h-11" autoComplete="off" maxLength={64} placeholder="例如 73d44fe9" />
      <FieldError>{errors.deviceSerial}</FieldError>
    </TextField>
    <Select fullWidth selectedKey={draft.shopPk || null} isDisabled={pending} isInvalid={Boolean(errors.shopPk)} onSelectionChange={(key) => edit('shopPk', key == null ? '' : String(key))}>
      <Label>{fieldLabels.shopPk}</Label>
      <Select.Trigger className="h-11"><Select.Value /><Select.Indicator /></Select.Trigger>
      <Select.Popover><ListBox>{options.map((shop) => <ListBox.Item key={shop.id} id={String(shop.id)} textValue={displayShopName(shop, `shopPk ${shop.id}`)}>{displayShopName(shop, `shopPk ${shop.id}`)}<ListBox.ItemIndicator /></ListBox.Item>)}</ListBox></Select.Popover>
      <FieldError>{errors.shopPk}</FieldError>
    </Select>
    <TextField className="min-w-0" name="machineLabel" value={draft.machineLabel} isRequired isDisabled={pending} isInvalid={Boolean(errors.machineLabel)} onChange={(value) => edit('machineLabel', value)}>
      <Label>{fieldLabels.machineLabel}</Label>
      <Input fullWidth className="h-11" autoComplete="off" maxLength={100} placeholder="例如 4店-1号机" />
      <FieldError>{errors.machineLabel}</FieldError>
    </TextField>
    <TextField className="min-w-0" name="machineIndex" value={draft.machineIndex} isRequired isDisabled={pending} isInvalid={Boolean(errors.machineIndex)} onChange={(value) => edit('machineIndex', value)}>
      <Label>{fieldLabels.machineIndex}</Label>
      <Input fullWidth className="h-11" autoComplete="off" inputMode="numeric" placeholder="同一店铺内唯一，从 1 开始" />
      <FieldError>{errors.machineIndex}</FieldError>
    </TextField>
    {editing === undefined && <p className="erp-table-meta">新设备默认启用；序列号创建后只读。</p>}
    <div className="flex flex-wrap gap-3">
      <Button type="button" variant="secondary" className="h-11" isDisabled={pending} onPress={onCancel}>取消</Button>
      <Button type="submit" className="h-11" isDisabled={pending}>保存</Button>
    </div>
  </form>;
}

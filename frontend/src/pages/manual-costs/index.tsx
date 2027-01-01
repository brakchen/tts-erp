import { ReadCooldown, ReadToast } from '../../shared/read-toast';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Button, Checkbox, Input, Label, ListBox, Modal, Select, Table, Tooltip, toast } from '@heroui/react';
import { displayShopName } from '../../shared/shop-name';
import OffsetPagination from '../../shared/OffsetPagination';
import PageIntro from '../../shared/PageIntro';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import type { PageProps } from '../../shared/contracts';
import { ApiError, requestJson, scheduleReadDelay } from '../../shared/api/client';
import { commandFailure } from '../../shared/api/command-errors';
import { parseIdentityJson } from '../../shared/api/identity-json';
import { withinRequestLifetime } from '../../shared/api/request-lifetime';
import { count, decodeHistory, decodeMissing, decodeProducts, decodeSaved, decodeShops, fieldLabels, fieldsEqual, initialFields, validateFields, type Fields, type History, type Product, type Shop } from './contracts';
import CostFields from './CostFields';
import CostImport from './CostImport';

type View = 'all' | 'missing' | 'recent';
interface Editor { target: Product; fields: Fields; errors: Record<string, string> }
interface List { key: string; loading: boolean; products?: Product[]; history?: History[]; total?: string | null; totalPhoto?: string; error?: string }
const limit = 50;
const shopPath = '/v2/commerce/channel-accounts?platform=tiktok&limit=500';
const statuses = { ACTIVATE: '在售', DELETED: '下架', SELLER_DEACTIVATED: '停售' };
const catalogueColumns = [
  { id: 'shop', label: '店铺', minWidth: 216 },
  { id: 'spu_id', label: 'SPU', minWidth: 200 },
  { id: 'title', label: '标题', minWidth: 264 },
  { id: 'status', label: '状态', sortable: true, minWidth: 84 },
  { id: 'unit_cost', label: '采购价', sortable: true, minWidth: 128 },
  { id: 'created_at', label: '创建时间', sortable: true, minWidth: 264 },
  { id: 'updated_at', label: '更新时间', sortable: true, minWidth: 264 },
  { id: 'image', label: '图片', minWidth: 128 },
  { id: 'action', label: '操作', minWidth: 116 },
] as const;
const historyColumns = [
  { label: '店铺', minWidth: 216 },
  { label: 'SPU', minWidth: 200 },
  { label: '标题', minWidth: 264 },
  { label: '变更前', minWidth: 136 },
  { label: '变更后', minWidth: 136 },
  { label: '备注', minWidth: 232 },
  { label: '生效 / 结束', minWidth: 284 },
  { label: '提交时间', minWidth: 284 },
  { label: '操作', minWidth: 140 },
] as const;
function statusLabel(status: string | null) { return status && Object.hasOwn(statuses, status) ? statuses[status as keyof typeof statuses] : status ?? '—'; }
function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const message = error.status >= 500 ? `数据服务暂不可用（HTTP ${error.status}），请重试或联系管理员`
      : error.status >= 200 && error.status < 300 ? '列表响应格式不兼容，请联系管理员核对服务版本'
        : commandFailure(error, {}).message;
    return `${message}${error.requestId ? ` · 请求编号 ${error.requestId}` : ''}`;
  }
  return '读取失败，请检查网络后重试';
}

export default function PurchasePrices({ bootstrap }: PageProps) {
  const canWrite = bootstrap.roleCapabilities?.readwrite === true;
  const [shopsLoading, setShopsLoading] = useState(false);
  const [shops, setShops] = useState<Shop[]>(); const [shopError, setShopError] = useState(''); const [shopRefresh, setShopRefresh] = useState(0);
  const [shopId, setShopId] = useState(''); const [view, setView] = useState<View>('all');
  const [searchInput, setSearchInput] = useState(''); const [query, setQuery] = useState(''); const [offset, setOffset] = useState(0);
  const [status, setStatus] = useState(''); const [hasOrders, setHasOrders] = useState(false); const [missingPrice, setMissingPrice] = useState(false);
  const [sort, setSort] = useState('status'); const [order, setOrder] = useState('asc'); const [onlyPhoto, setOnlyPhoto] = useState(false);
  const [refresh, setRefresh] = useState(0); const [list, setList] = useState<List>({ key: '', loading: false });
  const [editor, setEditor] = useState<Editor>(); const [image, setImage] = useState<string>(); const [brokenImages, setBrokenImages] = useState<Record<string, boolean>>({});
  const [saveBusy, setSaveBusy] = useState(false); const [importBusy, setImportBusy] = useState(false); const pending = saveBusy || importBusy;
  const [writeFenced, setWriteFenced] = useState(false); const [cooldown, setCooldown] = useState(false); const [denied, setDenied] = useState(false);
  const singleFlight = useRef(false); const mounted = useRef(true); const notBefore = useRef(0);
  const cancelDelay = useRef<(() => void) | undefined>(undefined); const writeController = useRef<AbortController | undefined>(undefined);
  const saveToast = useRef<string | undefined>(undefined); const canWriteRef = useRef(canWrite); canWriteRef.current = canWrite;
  const gate = useCallback((error: unknown) => {
    const delay = error instanceof ApiError ? (error.retryAfter ?? 0) * 1000 : 0;
    if (delay <= 0) return;
    notBefore.current = Math.max(notBefore.current, performance.now() + delay); cancelDelay.current?.(); setCooldown(true);
    cancelDelay.current = scheduleReadDelay(() => { if (mounted.current) setCooldown(false); }, notBefore.current - performance.now());
  }, []);
  useEffect(() => { mounted.current = true; return () => {
    mounted.current = false; cancelDelay.current?.(); writeController.current?.abort();
    if (saveToast.current) toast.close(saveToast.current);
  }; }, []);
  // biome-ignore lint/correctness/useExhaustiveDependencies: shopRefresh 是「重试店铺」计数，变化时需要重新读取店铺列表，函数体内不引用它
  useEffect(() => {
    if (performance.now() < notBefore.current) { setShopsLoading(false); return; }
    const controller = new AbortController(); let current = true; setShopsLoading(true); setShopError('');
    void requestJson<unknown>(bootstrap.rootPath, shopPath, { signal: controller.signal }, parseIdentityJson).then(({ data }) => {
      const result = decodeShops(data); if (current) setShops(result);
    }).catch((error: unknown) => { if (current) { setShopError(errorMessage(error)); gate(error); } })
      .finally(() => { if (current) setShopsLoading(false); });
    return () => { current = false; controller.abort(); };
  }, [bootstrap.rootPath, shopRefresh, gate]);
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (shopId) params.set('shop_pk', shopId);
  if (view !== 'missing' && query) params.set('q', query);
  if (view === 'all') {
    params.set('sort', sort); params.set('order', order);
    if (status) params.set('status', status); if (hasOrders) params.set('has_orders', 'true'); if (missingPrice) params.set('missing_purchase_cost', 'true');
  }
  const path = `${view === 'all' ? '/v2/commerce/channel-products' : view === 'missing' ? '/v2/reporting/missing-cost-products' : '/v2/reporting/purchase-prices'}?${params}`;
  // biome-ignore lint/correctness/useExhaustiveDependencies: refresh 是保存/导入成功后的手动刷新计数，变化时需要重新读取列表，函数体内不引用它
  useEffect(() => {
    if (performance.now() < notBefore.current) return;
    const controller = new AbortController(); let current = true; setList({ key: path, loading: true });
    void requestJson<unknown>(bootstrap.rootPath, path, { signal: controller.signal }, parseIdentityJson).then(({ data, headers }) => {
      const result: Pick<List, 'products' | 'history' | 'total' | 'totalPhoto'> = view === 'all' ? { products: decodeProducts(data), total: count(headers.get('X-Total-Count')) }
        : view === 'missing' ? (() => { const value = decodeMissing(data); return { products: value.items, totalPhoto: value.totalPhoto }; })()
          : (() => { const value = decodeHistory(data); return { history: value.items, total: value.total }; })();
      if (shopId && (result.products?.some((row) => row.shop_pk !== shopId) || result.history?.some((row) => row.shop_pk !== shopId))) throw new Error('店铺身份不匹配');
      if (current) setList({ key: path, loading: false, ...result });
    }).catch((error: unknown) => { if (current) { setList({ key: path, loading: false, error: errorMessage(error) }); gate(error); } });
    return () => { current = false; controller.abort(); };
  }, [bootstrap.rootPath, path, shopId, view, refresh, gate]);
  const currentList = list.key === path ? list : { key: path, loading: false };
  const products = (currentList.products ?? []).filter((row) => view !== 'missing' || !onlyPhoto || row.missing_photo === true);
  const nextPageExhausted = currentList.total != null ? BigInt(offset) + BigInt(limit) >= BigInt(currentList.total)
    : (currentList.products ?? currentList.history ?? []).length < limit;
  const commandBlocked = !canWrite || pending || writeFenced || cooldown || denied;
  function shopName(pk: string) { const shop = shops?.find((item) => item.id === pk); return shop ? displayShopName(shop, `店铺 #${pk}`) : `店铺 #${pk}`; }
  function changeScope(action: () => void) { if (!singleFlight.current && performance.now() >= notBefore.current) { action(); setOffset(0); } }
  function closeEditor() { if (!singleFlight.current) setEditor(undefined); }
  function change(key: keyof Fields, value: string) {
    if (!singleFlight.current) setEditor((previous) => previous ? { ...previous, fields: { ...previous.fields, [key]: value }, errors: {} } : previous);
  }
  async function save() {
    if (!editor || !canWriteRef.current || denied || writeFenced || singleFlight.current || performance.now() < notBefore.current
      || fieldsEqual(initialFields(editor.target), editor.fields)) return;
    const attempt = editor; const errors = validateFields(attempt.fields);
    if (Object.keys(errors).length) {
      setEditor({ ...attempt, errors });
      return;
    }
    singleFlight.current = true; setSaveBusy(true);
    if (saveToast.current) toast.close(saveToast.current);
    const notification = toast('处理中', { isLoading: true, timeout: 0 }); saveToast.current = notification;
    const controller = new AbortController(); writeController.current = controller;
    try {
      const body = { spu_pk: attempt.target.id, spu_id: attempt.target.spu_id, unit_cost: attempt.fields.unit_cost,
        currency: attempt.fields.currency, note: attempt.fields.note, ...(attempt.fields.valid_from ? { valid_from: attempt.fields.valid_from } : {}) };
      const { data, status: responseStatus } = await withinRequestLifetime(controller, (signal) => requestJson<unknown>(bootstrap.rootPath,
        '/v2/reporting/purchase-prices', { method: 'POST', body: JSON.stringify(body), signal }, parseIdentityJson));
      if (responseStatus !== 201) throw new Error('提交响应未确认');
      decodeSaved(data, attempt.target);
      if (!mounted.current || writeController.current !== controller) return;
      setEditor(undefined); setRefresh((value) => value + 1);
      saveToast.current = toast.update(notification, '处理成功', { variant: 'success', isLoading: false, timeout: 4000 });
    } catch (error: unknown) {
      if (!mounted.current || writeController.current !== controller) return;
      gate(error); const failure = commandFailure(error, fieldLabels);
      const uncertain = !(error instanceof ApiError && error.status >= 400 && error.status < 500);
      if (uncertain) setWriteFenced(true);
      if (error instanceof ApiError && error.status === 403) setDenied(true);
      setEditor({ ...attempt, errors: failure.fieldErrors });
      if (Object.keys(failure.fieldErrors).length && !uncertain) {
        toast.close(notification); saveToast.current = undefined;
      } else saveToast.current = toast.update(notification, '处理失败', { variant: 'danger', isLoading: false, timeout: uncertain ? 0 : 6000,
        description: uncertain ? '保存结果未确认，请刷新页面核对采购价，避免重复提交。' : failure.message });
    } finally {
      if (writeController.current === controller) writeController.current = undefined;
      singleFlight.current = false; if (mounted.current) setSaveBusy(false);
    }
  }
  return <div className="erp-page">
    <PageIntro eyebrow="基础设置" title="维护商品采购价" />
    <section className="erp-panel erp-filter-workspace" aria-label="采购范围与筛选">
      <form aria-label="工作台筛选" className="space-y-3"
        onSubmit={(event) => { event.preventDefault(); changeScope(() => setQuery(searchInput.trim())); }}>
        <fieldset className="grid min-w-0 gap-3 lg:grid-cols-[20rem_minmax(0,1fr)]" aria-label="店铺与搜索">
          <Select className="w-full min-w-0" value={shopId || 'all'} isDisabled={pending || cooldown} onChange={(key) => {
            if (typeof key === 'string') changeScope(() => setShopId(key === 'all' ? '' : key));
          }}>
            <Label>店铺</Label><Select.Trigger><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox>
              <ListBox.Item id="all" textValue="全部店铺">全部店铺</ListBox.Item>
              {shops?.map((shop) => <ListBox.Item key={shop.id} id={shop.id} textValue={`${displayShopName(shop, shop.shop_id)} · ${shop.shop_id} · #${shop.id}`}>{displayShopName(shop, shop.shop_id)} · {shop.shop_id} · #{shop.id}</ListBox.Item>)}
            </ListBox></Select.Popover>
          </Select>
          {view !== 'missing' && <fieldset className="erp-filter-row flex-nowrap" aria-label="搜索商品">
            <label className="flex-1" htmlFor="purchase-price-search">搜索<Input id="purchase-price-search" fullWidth aria-label="按 SPU 或标题搜索" placeholder="SPU ID 或商品标题" maxLength={200}
              value={searchInput} disabled={pending || cooldown} onChange={(event) => setSearchInput(event.target.value)} /></label>
            <Button type="submit" isDisabled={pending || cooldown}>搜索</Button>
          </fieldset>}
        </fieldset>
        {view === 'all' && <fieldset className="erp-filter-row" aria-label="商品状态筛选">
          <Select className="w-40 max-w-full" value={`choice:${status}`} isDisabled={pending || cooldown} onChange={(key) => { if (typeof key === 'string') changeScope(() => setStatus(key.slice(7))); }}>
            <Label>状态</Label><Select.Trigger><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox>{[['', '全部'], ...Object.entries(statuses)].map(([value, label]) => <ListBox.Item key={value} id={`choice:${value}`} textValue={label}>{label}</ListBox.Item>)}</ListBox></Select.Popover>
          </Select>
          <Checkbox isSelected={hasOrders} isDisabled={pending || cooldown} onChange={(checked) => changeScope(() => setHasOrders(checked))}><Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control>仅看有单</Checkbox.Content></Checkbox>
          <Checkbox isSelected={missingPrice} isDisabled={pending || cooldown} onChange={(checked) => changeScope(() => setMissingPrice(checked))}><Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control>仅看缺采购价</Checkbox.Content></Checkbox>
        </fieldset>}
        {view === 'missing' && <div className="erp-filter-row">
          <Checkbox isSelected={onlyPhoto} isDisabled={pending || cooldown} onChange={setOnlyPhoto}><Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control>仅看本页缺图</Checkbox.Content></Checkbox>
          {currentList.totalPhoto != null && <span className="erp-table-meta">缺图总数 {currentList.totalPhoto}</span>}
        </div>}
      </form>
      <ReadToast title="店铺读取失败" error={shopError} blocked={cooldown || pending} retry={() => setShopRefresh((value) => value + 1)} retryLabel="重试店铺" />
      {!canWrite && <p>当前仅浏览</p>}
      {cooldown && <ReadCooldown message="请求频繁，请稍后再操作。" />}
    </section>
    <div className="erp-toolbar justify-between">
      <h2 className="erp-section-heading">{view === 'missing' ? '待补全采购价的商品' : view === 'recent' ? '最近提交记录' : '商品采购价明细'}</h2>
      <div className="flex min-w-0 flex-wrap items-center justify-end gap-3">
        <fieldset className="erp-tabs" aria-label="工作台视图">
          {([['all', '全部 SPU'], ['missing', '缺采购价候选'], ['recent', '最近提交']] as const).map(([key, label]) =>
            <Button key={key} className="whitespace-nowrap" variant={view === key ? 'primary' : 'ghost'} aria-pressed={view === key}
              isDisabled={pending || cooldown} onPress={() => changeScope(() => setView(key))}>{label}</Button>)}
        </fieldset>
        <CostImport rootPath={bootstrap.rootPath} blocked={commandBlocked || Boolean(editor)}
          onBusy={(busy) => { singleFlight.current = busy; setImportBusy(busy); }} onFence={setWriteFenced}
          onFailure={(error) => { gate(error); if (error instanceof ApiError && error.status === 403) setDenied(true); }}
          onImported={() => setRefresh((value) => value + 1)} />
      </div>
    </div>
    <ReadToast loading={shopsLoading || currentList.loading} title="正在读取成本数据…" /><ReadToast title="列表不可用" error={currentList.error} blocked={cooldown || pending} retry={() => setRefresh((value) => value + 1)} retryLabel="重试列表" />
    {currentList.products && <VirtualizedTable variant="secondary" className="erp-table" aria-label="SPU 采购价工作台" contentClassName="min-w-[105rem] erp-table-content"
      scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': 'SPU 表格滚动区域', tabIndex: 0 }}
      sortDescriptor={view === 'all' ? { column: sort, direction: order === 'asc' ? 'ascending' : 'descending' } : undefined}
      onSortChange={(descriptor) => { const column = String(descriptor.column); const direction = descriptor.direction === 'descending' ? 'desc' : 'asc'; changeScope(() => { setSort(column); setOrder(direction); }); }}>
          <Table.Header className="erp-table-head">{catalogueColumns.map((column) => (
            <Table.Column className="erp-table-column" key={column.id} id={column.id} minWidth={'minWidth' in column ? column.minWidth : undefined} isRowHeader={column.id === 'shop'} allowsSorting={view === 'all' && 'sortable' in column}>
              {({ sortDirection }) => view === 'all' && 'sortable' in column
                ? <Table.SortableColumnHeader className="justify-start gap-1" sortDirection={sortDirection}>{column.label}</Table.SortableColumnHeader>
                : column.label}
            </Table.Column>
          ))}</Table.Header><Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">当前页暂无商品</div>}>{products.map((product) =>
      <Table.Row className="erp-table-row" key={product.id} id={product.id}>
        <Table.Cell className="erp-table-cell"><p className="w-44 whitespace-normal break-words">{shopName(product.shop_pk)}</p></Table.Cell>
        <Table.Cell className="erp-table-cell"><p className="w-40 break-all">{product.spu_id}</p></Table.Cell>
        <Table.Cell className="erp-table-cell">{product.title ? <Tooltip delay={400}><p className="block w-56 truncate">{product.title}</p><Tooltip.Content>{product.title}</Tooltip.Content></Tooltip> : <p>—</p>}</Table.Cell>
        <Table.Cell className="erp-table-cell"><p>{statusLabel(product.status)}</p></Table.Cell>
        <Table.Cell className="erp-table-cell"><p>{product.unit_cost ?? '—'} {product.currency ?? '—'}</p></Table.Cell>
        <Table.Cell className="erp-table-cell"><p>{product.source_created_at ?? '—'}</p></Table.Cell>
        <Table.Cell className="erp-table-cell"><p>{product.source_updated_at ?? '—'}</p></Table.Cell>
        <Table.Cell className="erp-table-cell" focusMode="child">{product.image_url && !brokenImages[product.id] ? <Button className="erp-table-action" variant="ghost" aria-label={`放大图片 SPU ${product.spu_id}`} onPress={() => setImage(product.image_url!)}><img src={product.image_url} alt={`${product.title ?? product.spu_id} 主图`} width={64} height={64} loading="lazy" className="h-16 w-16 object-contain" onError={() => setBrokenImages((previous) => ({ ...previous, [product.id]: true }))} /></Button> : <span>暂无图片</span>}{product.missing_photo !== undefined && <p>{product.missing_photo ? '缺少主图' : '已有主图'}</p>}</Table.Cell>
        <Table.Cell className="erp-table-cell" focusMode="child"><Button className="erp-table-action" variant="secondary" size="sm" isDisabled={commandBlocked} onPress={() => setEditor({ target: { ...product }, fields: initialFields(product), errors: {} })}>编辑详情</Button></Table.Cell>
      </Table.Row>
    )}</Table.Body></VirtualizedTable>}
    {currentList.history && <VirtualizedTable variant="secondary" className="erp-table" aria-label="最近提交记录" contentClassName="min-w-[119rem] erp-table-content" scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': '历史表格滚动区域', tabIndex: 0 }}><Table.Header className="erp-table-head">{historyColumns.map((column, i) => <Table.Column className="erp-table-column" key={column.label} minWidth={'minWidth' in column ? column.minWidth : undefined} isRowHeader={i === 0}>{column.label}</Table.Column>)}</Table.Header><Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">暂无提交记录</div>}>{currentList.history.map((row) => <Table.Row className="erp-table-row" key={row.id} id={row.id}><Table.Cell className="erp-table-cell"><p className="w-44 whitespace-normal break-words">{shopName(row.shop_pk)}</p></Table.Cell><Table.Cell className="erp-table-cell"><p className="w-40 break-all">{row.spu_id}</p></Table.Cell><Table.Cell className="erp-table-cell"><p className="w-56 whitespace-normal break-words">{row.title ?? '—'}</p></Table.Cell><Table.Cell className="erp-table-cell">{row.prev_unit_cost ?? '—'} {row.prev_currency ?? '—'}</Table.Cell><Table.Cell className="erp-table-cell">{row.unit_cost} {row.currency}</Table.Cell><Table.Cell className="erp-table-cell"><p className="w-48 whitespace-normal break-words">{row.note ?? '—'}</p></Table.Cell><Table.Cell className="erp-table-cell"><p>{row.valid_from ?? '—'}</p><p>{row.valid_to ?? '当前有效'}</p></Table.Cell><Table.Cell className="erp-table-cell">{row.created_at ?? '—'}</Table.Cell><Table.Cell className="erp-table-cell" focusMode="child"><Button className="erp-table-action" variant="secondary" size="sm" isDisabled={pending || cooldown} onPress={() => changeScope(() => { setView('all'); setShopId(row.shop_pk); setQuery(row.spu_id); setSearchInput(row.spu_id); })}>查看当前商品</Button></Table.Cell></Table.Row>)}</Table.Body></VirtualizedTable>}
    <OffsetPagination label="采购工作台分页" offset={offset} pageSize={limit} total={currentList.total} hasNext={!currentList.error && !nextPageExhausted}
      disabled={pending || cooldown || currentList.loading} onPage={setOffset} />
    <Modal.Backdrop isOpen={editor !== undefined} isDismissable={!pending} onOpenChange={(open) => { if (!open) closeEditor(); }}>
      <Modal.Container size="lg" scroll="inside"><Modal.Dialog className="max-w-2xl gap-5 sm:p-8">
        <Modal.CloseTrigger aria-label="关闭编辑" isDisabled={pending} />
        <Modal.Header className="pr-8"><Modal.Heading className="text-xl font-semibold">编辑商品采购价</Modal.Heading></Modal.Header>
        <Modal.Body>{editor && <form id="purchase-price-editor" className="space-y-5" onSubmit={(event) => { event.preventDefault(); void save(); }}>
          <div className="space-y-1"><p className="break-words font-medium">{editor.target.title ?? '未命名商品'}</p><p className="text-sm text-muted">{shopName(editor.target.shop_pk)}</p><p className="break-all text-sm text-muted">SPU {editor.target.spu_id}</p></div>
          <CostFields fields={editor.fields} errors={editor.errors} disabled={commandBlocked} onChange={change} />
        </form>}</Modal.Body>
        <Modal.Footer className="gap-3 border-t border-separator pt-5">
          <Button variant="secondary" isDisabled={pending} onPress={closeEditor}>取消</Button>
          <Button type="submit" form="purchase-price-editor" isDisabled={commandBlocked || !editor || fieldsEqual(initialFields(editor.target), editor.fields)} isPending={saveBusy}>保存采购价</Button>
        </Modal.Footer>
      </Modal.Dialog></Modal.Container>
    </Modal.Backdrop>
    <Modal.Backdrop isOpen={image !== undefined} onOpenChange={(open) => { if (!open) setImage(undefined); }}><Modal.Container size="lg"><Modal.Dialog><Modal.CloseTrigger aria-label="关闭图片" /><Modal.Header><Modal.Heading>商品图片</Modal.Heading></Modal.Header><Modal.Body>{image && <img src={image} alt="商品主图放大" className="max-h-[70vh] max-w-full object-contain" />}</Modal.Body></Modal.Dialog></Modal.Container></Modal.Backdrop>
  </div>;
}

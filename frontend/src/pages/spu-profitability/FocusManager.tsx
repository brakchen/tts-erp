import { ReadToast, useLoadingToast } from '../../shared/read-toast';
import { NoticeToast } from '../../shared/notice-toast';
import { Button, Input, Label, ListBox, Modal, Select } from '@heroui/react';
import { useEffect, useRef, useState } from 'react';
import { displayShopName } from '../../shared/shop-name';
import { decodeOptions, type Shop } from './contracts';
import { parseIds } from './query';
import { useRead } from './useRead';
import { resolveProducts, type useFocusedSpus } from './useFocusedSpus';

type Focus = ReturnType<typeof useFocusedSpus>;
export function FocusStatus({focus}: {focus: Focus}) {
  useLoadingToast(focus.busy, '正在保存关注清单…');
  const title = focus.busy ? '' : focus.error || focus.notice;
  const action = focus.error
    ? { label: '重新读取关注事实', onPress: focus.retry, disabled: focus.cooling }
    : focus.undo ? { label: '撤销', onPress: () => void focus.undo?.(), disabled: focus.disabled } : undefined;
  return <NoticeToast source={`spu-focus-${focus.managedShop || 'current'}`} title={title}
    description={focus.error ? focus.notice || undefined : undefined}
    tone={focus.error ? 'danger' : focus.uncertain ? 'warning' : 'success'}
    timeout={focus.error || focus.uncertain || focus.undo ? 0 : 4000} action={action} />;
}

export default function FocusManager({focus, root, shops, name, write, show}: {
  focus: Focus; root: string; shops?: Shop[]; name?: string; write: boolean; show: () => void;
}) {
  const shop = focus.managedShop;
  return <Modal.Backdrop isOpen onOpenChange={open => focus.setOpen(open)}>
    <Modal.Container className="erp-focus-drawer"><Modal.Dialog>
      <Modal.CloseTrigger aria-label="关闭管理关注" />
      <Modal.Header><Modal.Heading>管理关注{name && ` · ${name}`}</Modal.Heading></Modal.Header>
      <Modal.Body className="space-y-3">
        {shops && <Select aria-label="管理店铺" value={shop || null} placeholder="选择店铺"
          isDisabled={focus.busy || !!focus.uncertain} onChange={key => { if (typeof key === 'string') focus.selectShop(key); }}>
          <Label>管理店铺</Label>
          <Select.Trigger className="w-full"><Select.Value /><Select.Indicator /></Select.Trigger>
          <Select.Popover><ListBox>{shops.map(row => {
            const label = `${displayShopName(row, row.shop_id)} · ${row.shop_id}`;
            return <ListBox.Item key={row.id} id={row.id} textValue={label}>{label}</ListBox.Item>;
          })}</ListBox></Select.Popover>
        </Select>}
        <FocusStatus focus={focus} />
        {shop && <ShopMembers key={shop} shop={shop} root={root} focus={focus} write={write} />}
      </Modal.Body>
      <Modal.Footer><Button onPress={show}>查看关注大盘</Button></Modal.Footer>
    </Modal.Dialog></Modal.Container>
  </Modal.Backdrop>;
}

function ShopMembers({ focus, root, shop, write }: {
  focus: Focus; root: string; shop: string; write: boolean;
}) {
  const [query, setQuery] = useState('');
  const [search, setSearch] = useState('');
  const [raw, setRaw] = useState('');
  const [message, setMessage] = useState('');
  const [checking, setChecking] = useState(false);
  const request = useRef<AbortController | undefined>(undefined);
  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    const timer = setTimeout(() => setSearch(query.trim()), 250);
    return () => clearTimeout(timer);
  }, [query]);
  const params = new URLSearchParams({shop_pk: shop, q: search, limit:'100'});
  const options = useRead(root, search && search === query.trim() ? '/v2/commerce/channel-product-options?' + params : null, decodeOptions);
  const items = query.trim() ? options.data ?? [] : Array.from(focus.list?.values() ?? []);
  const disabled = checking || focus.disabled || options.blocked;
  const reading = !focus.list || options.loading || query.trim() !== search;
  useLoadingToast(reading && !options.error && !focus.error && !options.blocked, '正在读取商品…');
  useLoadingToast(checking && !focus.busy, '正在校验商品…');
  async function add() {
    const ids = parseIds(raw);
    if (!ids.length || ids.length > 500 || ids.some(id => id.length > 128)) {
      setMessage('请填写 1 至 500 个不同的 SPU ID，每个不超过 128 字符'); return;
    }
    const controller = new AbortController(); request.current = controller;
    setChecking(true); setMessage('');
    try {
      const found = new Set((await resolveProducts(root, shop, ids, controller.signal)).map(item => item.spu_id));
      if (controller.signal.aborted) return;
      const missing = ids.filter(id => !found.has(id));
      const valid = ids.filter(id => found.has(id) && !focus.list?.has(id));
      const count = valid.length ? await focus.save(valid, []) : 0;
      if (controller.signal.aborted || count === undefined) return;
      setMessage(`新增 ${count} 个，重复或已关注 ${raw.trim().split(/[\s,，]+/).length - missing.length - count} 个，未匹配 ${missing.length} 个`);
      setRaw(missing.join(', '));
    } catch (error) {
      if (!controller.signal.aborted) { focus.hold(error); setMessage('商品校验失败，未提交，请重新校验'); }
    } finally { if (!controller.signal.aborted) setChecking(false); }
  }
  return <>
    <p>本店共享 · 已关注 {focus.list?.size ?? '—'} 个。{write ? '增删后立即保存。' : '当前为只读权限。'}</p>
    {write && <><textarea aria-label="批量添加 SPU ID" className="block w-full rounded-lg border p-2" disabled={disabled} value={raw} onChange={event => setRaw(event.target.value)} placeholder="粘贴 SPU ID，用空格、换行或逗号分隔" />
      <Button isDisabled={disabled} onPress={() => void add()}>校验并添加</Button>
      <NoticeToast source="spu-focus-add" title={message} tone={message.startsWith('新增') ? 'success' : 'warning'}
        timeout={message.startsWith('新增') ? 4000 : 0} /></>}
    <Input fullWidth aria-label="查找本店商品" maxLength={200} value={query} onChange={event => setQuery(event.target.value)} placeholder="按 ID 或标题搜索本店完整目录" />
    <ReadToast title="商品读取失败" error={options.error} />
    {options.error || reading ? null :
      items.length === 0 ? <p>{search ? '没有匹配的本店商品' : '本店还没有重点关注的 SPU'}</p> : items.map(item => {
        const active = focus.list!.has(item.spu_id);
        const label = active ? '取消关注' : '关注';
        return <div key={item.spu_id} className="flex items-center justify-between gap-3 border-b py-2">
          <div className="min-w-0 break-all">{item.title}<small className="block">{item.spu_id}</small></div>
          {write ? <Button className="shrink-0" size="sm" aria-label={label + ' ' + (item.title || item.spu_id)} isDisabled={disabled} onPress={() => void focus.toggle(item.spu_id, active)}>{label}</Button> : active && '已关注'}
        </div>;
      })}
    {items.length === 100 && search && <p>仅显示前 100 个匹配项，请缩小搜索范围。</p>}
  </>;
}

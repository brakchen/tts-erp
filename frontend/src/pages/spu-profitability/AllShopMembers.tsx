import { Button, Checkbox, Input } from '@heroui/react';
import { useEffect, useState } from 'react';
import OffsetPagination from '../../shared/OffsetPagination';
import { useLoadingToast } from '../../shared/read-toast';
import { array, identity, record } from './contracts';
import { parseIds } from './query';
import type { useFocusedSpus } from './useFocusedSpus';
import { useRead } from './useRead';

const limit = 50;
function decodePage(raw: unknown, catalog: boolean) {
  const { total, items } = record(raw);
  if (typeof total !== 'number' || !Number.isSafeInteger(total) || total < 0) throw new Error('商品数无效');
  const rows = array(items).map(value => {
    const r = record(value);
    if (typeof r.isFocused !== 'boolean' || (!catalog && !r.isFocused)) throw new Error('关注状态无效');
    return {
      pk: identity(r.spuPk), id: identity(r.spuId), title: typeof r.title === 'string' ? r.title : '',
      shop: identity(r.shopPk), shopName: identity(r.shopName), shopId: identity(r.shopId), active: r.isFocused,
    };
  });
  return { total, rows };
}

export default function AllShopMembers({root, write, focus}: {
  root: string; write: boolean; focus: ReturnType<typeof useFocusedSpus>;
}) {
  const [catalog, setCatalog] = useState(false);
  const [query, setQuery] = useState('');
  const [search, setSearch] = useState('');
  const [offset, setOffset] = useState(0);
  const [picked, setPicked] = useState<string[]>([]);
  const [raw, setRaw] = useState('');
  const [invalid, setInvalid] = useState('');
  const [ambiguous, setAmbiguous] = useState<string[]>([]);
  useEffect(() => {
    const timer = setTimeout(() => setSearch(query.trim()), 250);
    return () => clearTimeout(timer);
  }, [query]);
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (catalog) params.set('catalog', 'true');
  if (search) params.set('q', search);
  const pending = query.trim() !== search;
  const page = useRead(root, pending ? null : '/v2/reporting/focused-spus/all?' + params,
    value => decodePage(value, catalog), focus.version);
  useLoadingToast(page.loading || pending, '正在读取商品…');
  const data = page.data;
  useEffect(() => {
    if (data && offset && offset >= data.total) setOffset(0);
  }, [data, offset]);
  const disabled = focus.disabled || page.blocked || !data || pending;
  const eligible = (data?.rows ?? []).filter(row => !focus.denied.has(row.shop) && row.active !== catalog);
  const allPicked = eligible.length > 0 && eligible.every(row => picked.includes(row.pk));
  function filter(text: string) {
    setQuery(text); setOffset(0);
  }
  function switchView(next: boolean) {
    if (next !== catalog) { setCatalog(next); setPicked([]); filter(''); setSearch(''); }
  }
  function select(keys: string[], next: boolean) {
    setPicked(old => next ? [...new Set([...old, ...keys])] : old.filter(pk => !keys.includes(pk)));
  }
  async function applySelection() {
    if (disabled || !picked.length || picked.length > 500) return;
    const result = await focus.bulk(catalog ? {addSpuPks: picked} : {removeSpuPks: picked});
    if (result) { setPicked([]); setOffset(0); }
  }
  async function pasteIds() {
    const ids = parseIds(raw);
    if (!ids.length || ids.length > 500 || ids.some(id => id.length > 128)) {
      setInvalid('请填写 1 至 500 个不同的 SPU ID，每个不超过 128 字符'); return;
    }
    setInvalid('');
    const result = await focus.bulk({addSpuIds: ids});
    if (!result) return;
    setPicked([]);
    setRaw(result.unmatched.join('\n'));
    setAmbiguous(result.ambiguous);
    filter(result.ambiguous[0] ?? '');
    if (!result.ambiguous.length && !result.unmatched.length) switchView(false);
  }
  return <>
    {write && <div className="flex gap-2" role="group" aria-label="跨店关注管理">
      {[false, true].map(add => <Button key={String(add)} size="sm" aria-pressed={catalog === add}
        variant={catalog === add ? 'primary' : 'secondary'} isDisabled={focus.busy} onPress={() => switchView(add)}>
        {add ? '添加关注' : '已关注'}
      </Button>)}
    </div>}
    {catalog && write && <div className="space-y-2">
      <textarea className="block w-full rounded-lg border p-2" aria-label="批量添加 SPU ID"
        disabled={focus.busy} placeholder="粘贴不同店铺的 SPU ID，用空格、逗号或换行分隔"
        value={raw} onChange={event => { setRaw(event.target.value); setInvalid(''); }} />
      <Button size="sm" isDisabled={disabled || !raw.trim()} onPress={() => void pasteIds()}>批量添加</Button>
      {invalid && <p role="alert">{invalid}</p>}
      {ambiguous.length > 0 && <div className="flex flex-wrap items-center gap-1">多店同 ID，按店铺勾选
        {ambiguous.map(id => <Button key={id} size="sm" variant="secondary" isDisabled={focus.busy}
          onPress={() => filter(id)}>{id}</Button>)}
      </div>}
    </div>}
    <Input fullWidth aria-label="搜索跨店商品" value={query} disabled={focus.busy} maxLength={200}
      placeholder={catalog ? '搜索全部商品名称、ID 或店铺' : '搜索已关注商品名称、ID 或店铺'}
      onChange={event => filter(event.target.value)} />
    <div className="erp-focus-batch flex flex-wrap items-center gap-2">
      {write && <Checkbox slot={null} aria-label="全选本页可操作商品" isDisabled={disabled || !eligible.length}
        isSelected={allPicked} isIndeterminate={!allPicked && eligible.some(r => picked.includes(r.pk))}
        onChange={next => select(eligible.map(row => row.pk), next)}>
        <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
      </Checkbox>}
      <span className="erp-table-meta">{catalog || query.trim() ? '匹配' : '已关注'} {data?.total ?? '—'} 个</span>
      {!!picked.length && <Button variant="ghost" size="sm" isDisabled={focus.busy} onPress={() => setPicked([])}>清空已选</Button>}
      {write && <Button size="sm" className="ml-auto" variant={catalog ? 'primary' : 'danger'}
        isDisabled={disabled || !picked.length || picked.length > 500} onPress={() => void applySelection()}>
        {catalog ? '关注已选' : '取消关注'}（{picked.length}）
      </Button>}
      {picked.length > 500 && <p role="alert">每次最多操作 500 个商品</p>}
    </div>
    {data && picked.some(pk => !data.rows.some(row => row.pk === pk)) &&
      <small className="erp-table-meta">已选商品包含其他页或其他搜索结果中的商品</small>}
    {page.error && <p role="alert">商品读取失败 <Button size="sm" isDisabled={page.blocked} onPress={focus.retry}>重试</Button></p>}
    {data && !data.total && <p>{query.trim() ? '没有匹配的商品' : catalog ? '暂无可用商品' : '全部店铺暂无关注商品'}</p>}
    <div>{data?.rows.map(row => {
      const label = `${row.title || row.id} · ${row.shopName} · ${row.shopId}`;
      const locked = disabled || focus.denied.has(row.shop);
      return <div key={row.pk} className="flex items-center gap-3 border-b py-3">
        {write && <Checkbox slot={null} aria-label={`选择 ${label}`} isDisabled={locked || row.active === catalog}
          isSelected={picked.includes(row.pk)} onChange={next => select([row.pk], next)}>
          <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
        </Checkbox>}
        <div className="min-w-0 flex-1">
          <span className="line-clamp-2" title={row.title}>{row.title || row.id}</span>
          <small className="block break-all erp-table-meta">{row.shopName}{row.shopId !== row.shopName && ' · ' + row.shopId}</small>
          <small className="block break-all erp-table-meta">SPU ID · {row.id}</small>
        </div>
        {write && (catalog && row.active ? <small>已关注</small> :
          <Button className="shrink-0" variant="ghost" size="sm" isDisabled={locked}
            aria-label={`${row.active ? '取消关注' : '关注'} ${label}`}
            onPress={() => { setPicked([]); void focus.toggle(row.id, row.active, row.shop); }}>
            {row.active ? '取消关注' : '关注'}
          </Button>)}
      </div>;
    })}</div>
    {data && data.total > limit && <OffsetPagination label="跨店商品分页" offset={offset} pageSize={limit}
      total={data.total} disabled={focus.busy || page.blocked} onPage={setOffset} />}
  </>;
}

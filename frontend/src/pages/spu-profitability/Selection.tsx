import type { useFocusedSpus } from './useFocusedSpus';
import { ReadToast } from '../../shared/read-toast';
import { useEffect, useRef, useState } from 'react';
import { Button, Checkbox, Input, Tag, TagGroup, TextField } from '@heroui/react';
import { ApiError, requestJson, scheduleReadDelay } from '../../shared/api/client';
import { parseIdentityJson } from '../../shared/api/identity-json';
import { withinRequestLifetime } from '../../shared/api/request-lifetime';
import { array, decodeOptions, identity, record, type Option } from './contracts';
import { parseIds } from './query';
import { useOperationToast } from '../../shared/operation-toast';

export default function Selection({ root, shopPk, allShops = false, focused, canWrite, blocked, fence, applied, onApply, onFocused, save }: {
  save?: ReturnType<typeof useFocusedSpus>['save'];
  root: string; shopPk: string; allShops?: boolean; focused: boolean; canWrite: boolean; blocked: boolean; fence: { current: number }; applied: string[];
  onApply: (ids: string[]) => void; onFocused: (count: number | null) => void;
}) {
  const [draft, setDraft] = useState<string[]>(applied); const [choices, setChoices] = useState<Option[]>([]);
  const [query, setQuery] = useState('');
  const [searching, setSearching] = useState(false);
  const [loading, setLoading] = useState(false); const [busy, setBusy] = useState(false); const [notice, setNotice] = useState('');
  const notify = useOperationToast();
  const [revision, setRevision] = useState(0); const [needsCheck, setNeedsCheck] = useState(() => focused && performance.now() < fence.current); const [cooldown, setCooldown] = useState(() => performance.now() < fence.current);
  const [forbidden, setForbidden] = useState(false);
  const lifetime = useRef<AbortController | undefined>(undefined); const pending = useRef(false); const cancelDelay = useRef<(() => void) | undefined>(undefined);
  const notBefore = fence;
  const resolveController = useRef<AbortController | undefined>(undefined); const resolveGeneration = useRef(0);
  function cancelResolution() { resolveGeneration.current += 1; resolveController.current?.abort(); resolveController.current = undefined; pending.current = false; setBusy(false); }
  function hold(error: unknown) { if (error instanceof ApiError && error.retryAfter) { notBefore.current = Math.max(notBefore.current, performance.now() + error.retryAfter * 1000); setCooldown(true); cancelDelay.current?.(); cancelDelay.current = scheduleReadDelay(() => setCooldown(false), notBefore.current - performance.now()); } }
  const focusedCallback = useRef(onFocused); focusedCallback.current = onFocused;
  const optionsPath = '/v2/commerce/channel-product-options';
  useEffect(() => { if (!focused) setDraft(applied); }, [applied, focused]);
  useEffect(() => {
    const controller = new AbortController(); lifetime.current = controller; pending.current = false;
    const cooling = performance.now() < notBefore.current;
    setDraft(focused ? [] : applied); setChoices([]); if (!focused || !revision) setQuery(''); setBusy(false); setNotice(''); setNeedsCheck(false); setCooldown(cooling); cancelDelay.current?.();
    if (cooling) {
      setLoading(false); setNotice('服务端冷却尚未结束；到期后请明确重试读取或搜索。'); setNeedsCheck(focused); if (focused) focusedCallback.current(null);
      cancelDelay.current = scheduleReadDelay(() => setCooldown(false), notBefore.current - performance.now());
      return () => { controller.abort(); resolveController.current?.abort(); cancelDelay.current?.(); };
    }
    // Only focused-list reads invalidate the parent's focused overview.
    if (!shopPk || !focused) { setLoading(false); if (focused) focusedCallback.current(null); return () => controller.abort(); }
    setLoading(true); focusedCallback.current(null);
    void (async () => {
      for (let attempt=0; attempt<2; attempt++) {
      const items: Option[] = []; let offset = 0; let total = 0;
      do {
        const result = await withinRequestLifetime(new AbortController(), (signal) => requestJson<unknown>(root, `/v2/reporting/focused-spus/${shopPk}?limit=500&offset=${offset}`, { signal }, parseIdentityJson), controller.signal);
        const data = record(result.data); total = Number(data.total); const page = array(data.items);
        if (!Number.isSafeInteger(total) || total < 0 || identity(data.shopPk) !== shopPk) throw new Error('关注列表不完整，请重新读取');
        if (!page.length) break;
        items.push(...page.map((item) => { const row = record(item); return { spu_id: identity(row.spuId), title: typeof row.title === 'string' ? row.title : null, status: typeof row.status === 'string' ? row.status : null }; })); offset += page.length;
      } while (offset < total);
      if (controller.signal.aborted) return;
      const unique = [...new Map(items.map((item) => [item.spu_id, item])).values()];
      if (unique.length !== total || offset !== total) continue;
      setChoices(unique); setDraft(unique.map((item) => item.spu_id)); focusedCallback.current(total); setLoading(false); return;
      }
      throw new Error("关注列表变化，请重新读取");
    })().catch((error: unknown) => { if (!controller.signal.aborted) { hold(error); setNotice(error instanceof Error ? error.message : '关注读取失败'); setLoading(false); setNeedsCheck(true); } });
    return () => { controller.abort(); resolveController.current?.abort(); cancelDelay.current?.(); };
    // An applied standard selection has a separate effect; only shop/profile invalidates this lifetime.
  }, [root, shopPk, focused, revision]);
  useEffect(() => {
    setSearching(false);
    if (!shopPk || !query.trim() || busy || needsCheck || performance.now() < notBefore.current) return;
    const controller = new AbortController(); const timer = setTimeout(() => {
      setSearching(true);
      const params = new URLSearchParams({ shop_pk: shopPk, q: query, limit: '50' });
      void withinRequestLifetime(controller, (signal) => requestJson<unknown>(root, `${optionsPath}?${params}`, { signal }, parseIdentityJson)).then(({ data }) => {
        const result = decodeOptions(data); if (!controller.signal.aborted) setChoices((old) => [...new Map([...old.filter((item) => draft.includes(item.spu_id)), ...result].map((item) => [item.spu_id, item])).values()]);
      }).catch((error: unknown) => { if (!controller.signal.aborted) { hold(error); notify.failure('商品搜索失败', error instanceof Error ? error.message : undefined); } })
        .finally(() => { if (!controller.signal.aborted) setSearching(false); });
    }, 250);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [root, shopPk, query, draft, busy, needsCheck, notify]);
  async function change(next: string[]): Promise<boolean> {
    if (pending.current || loading || cooldown || needsCheck || blocked || performance.now() < notBefore.current) return false;
    if (!focused) { if (next.length > 100) { notify.warning('最多选择 100 个 SPU'); return false; } setDraft(next); setNotice(''); return true; }
    if (!canWrite || !shopPk || forbidden) return false;
    const add = next.filter((id) => !draft.includes(id)); const remove = draft.filter((id) => !next.includes(id));
    if (!add.length && !remove.length) return true;
    pending.current = true; setBusy(true); setNotice(''); const scope = lifetime.current;
    try {
      // One explicit mutation at a time; never replay a failed or uncertain PATCH.
      const changes = await save?.(add, remove, 'manager');
      if (!changes || scope?.signal.aborted) return false;
      setDraft(next); setRevision(value => value+1);
      notify.success(`实际变更 ${changes.length} 个，重复或已有 ${add.length+remove.length-changes.length} 个`);
      return true;
    } catch (error: unknown) {
      if (scope?.signal.aborted) return false;
      setNeedsCheck(true); focusedCallback.current(null); notify.failure('保存未确认', `${error instanceof Error ? error.message : '保存未确认'}；原选择保留。请先重新读取关注事实，再决定后续修改。`, { uncertain: true });
      if (error instanceof ApiError && error.status === 403) setForbidden(true);
      hold(error);
      return false;
    } finally { if (!scope?.signal.aborted) { pending.current = false; setBusy(false); } }
  }
  async function resolveIds(ids: string[], pasted = false) {
    if (disabled || pending.current || performance.now() < notBefore.current) return;
    const maximum = focused ? 500 : 100;
    const next = [...new Set([...draft, ...ids])]; if (!ids.length || ids.length > maximum || (!focused && next.length > maximum)) { notify.warning(`一次最多 ${maximum} 个 SPU${focused ? '' : '，含已选项'}`); return; }
    if (ids.some(id=>id.length>128)) { notify.warning('单个商品 ID 不能超过 128 个字符'); return; }
    if (pasted) setQuery(ids.join(', '));
    pending.current = true; setBusy(true); const scope = lifetime.current; const found: Option[] = [];
    const controller = new AbortController(); resolveController.current?.abort(); resolveController.current = controller; const generation = ++resolveGeneration.current;
    const cancel = () => controller.abort(); scope?.signal.addEventListener('abort', cancel, { once: true });
    try {
      for (let offset = 0; offset < ids.length; offset += 25) {
        const params = new URLSearchParams({ shop_pk: shopPk, spu_ids: ids.slice(offset, offset + 25).join(','), limit: '25' });
        const result = await withinRequestLifetime(new AbortController(), (signal) => requestJson<unknown>(root, `${optionsPath}?${params}`, { signal }, parseIdentityJson), controller.signal); found.push(...decodeOptions(result.data));
      }
      if (scope?.signal.aborted || controller.signal.aborted || generation !== resolveGeneration.current) return;
      const returned = new Set(found.map((item) => item.spu_id)); const missing = ids.filter((id) => !returned.has(id));
      setChoices((old) => [...new Map([...old, ...found].map((item) => [item.spu_id, item])).values()]); pending.current = false; setBusy(false);
      const saved = await change([...new Set([...draft, ...ids.filter((id) => returned.has(id))])]);
      if (!saved || scope?.signal.aborted || controller.signal.aborted || generation !== resolveGeneration.current) return;
      setQuery(missing.join(', '));
      if (missing.length && (pasted || returned.size)) notify.warning('部分 SPU 未添加', `未添加当前店铺无法确认的 SPU：${missing.join('、')}`);
    } catch (error: unknown) { if (!scope?.signal.aborted && !controller.signal.aborted && generation === resolveGeneration.current) { hold(error); setNotice(error instanceof Error ? error.message : '批量解析失败'); } }
    finally { scope?.signal.removeEventListener('abort', cancel); if (!scope?.signal.aborted && generation === resolveGeneration.current) { pending.current = false; setBusy(false); resolveController.current = undefined; } }
  }
  const disabled = (!shopPk && !allShops) || loading || busy || cooldown || needsCheck || blocked || forbidden || focused && !canWrite;
  const unapplied = !focused && (draft.length !== applied.length || draft.some((id) => !applied.includes(id)));
  const selected = draft.map((id) => choices.find((item) => item.spu_id === id) ?? { spu_id: id, title: null, status: null });
  const options = [...new Map([...selected, ...choices].map((item) => [item.spu_id, item])).values()];
  return <section aria-label={focused ? '重点关注 SPU' : 'SPU 范围'} className="erp-spu-selection space-y-3">
    <div className="erp-spu-selection-heading">
      <h2 className="erp-section-heading">{focused ? '重点关注 SPU' : 'SPU 范围'}</h2>
      <TextField className="erp-spu-selection-search" value={query} onChange={setQuery} aria-label="按 SPU ID / 标题搜索" isDisabled={allShops || disabled && !busy} isReadOnly={busy}>
        <div id="spu-selection-field" className="erp-spu-selection-field" role="group" aria-label="SPU 搜索与已选标签">
          {selected.length > 0 && <TagGroup aria-label={focused ? '已关注 SPU 标签' : '已选 SPU 标签'} disabledKeys={disabled ? draft : []} onRemove={(keys) => { void change(draft.filter((id) => !keys.has(id))); }} size="sm">
            <TagGroup.List>{selected.map((item) => <Tag key={item.spu_id} id={item.spu_id} aria-label={item.spu_id} aria-description={item.title ?? undefined} textValue={`${item.spu_id} ${item.title ?? ''}`}>
              <span className="min-w-0 break-all" title={item.title ?? item.spu_id}>{item.spu_id}</span><Tag.RemoveButton aria-label="移除 SPU" isDisabled={disabled} />
            </Tag>)}</TagGroup.List>
          </TagGroup>}
          <Input id="spu-search-input" className="erp-spu-query-input"
            placeholder={allShops ? '选择单个店铺后可按 SPU 搜索' : selected.length ? undefined : '输入 SPU ID 或标题'}
            onPaste={(event) => {
              const value = event.clipboardData.getData('text').trim();
              const ids = parseIds(value);
              if (!ids.length || (!/[,，\r\n\t]/.test(value) && !ids.every((id) => /^\d+$/.test(id) || (focused && /^[A-Za-z0-9]+[_-][A-Za-z0-9_-]+$/.test(id))))) return;
              event.preventDefault();
              void resolveIds(ids, true);
            }}
            onKeyDown={(event) => {
              if (event.key !== 'Enter' || event.nativeEvent.isComposing) return;
              const ids = parseIds(event.currentTarget.value);
              if (!ids.length) return;
              event.preventDefault();
              void resolveIds(ids);
            }} />
        </div>
      </TextField>
      {!focused && <div className="flex flex-wrap items-center gap-2"><Button id="btn-spu-apply" className={unapplied ? 'erp-spu-apply-pending' : undefined} isDisabled={disabled} onPress={() => onApply(draft)}>查询</Button><Button id="btn-spu-clear" variant="secondary" isDisabled={(!shopPk && !allShops) || loading || cooldown || needsCheck || blocked} onPress={() => { cancelResolution(); setDraft([]); setQuery(''); setNotice(''); onApply([]); }}>清空</Button>{unapplied && <span className="erp-spu-pending">有未应用的 SPU 选择，点击查询生效</span>}</div>}
    </div>
    {query.trim() && <fieldset id={focused ? 'focused-spu-select' : 'filter-spu-ids'} aria-label={focused ? '重点关注 SPU 多选' : '批量选择 SPU'} disabled={disabled} className="space-y-2"><legend className="sr-only">搜索结果</legend><div className="max-h-48 space-y-2 overflow-y-auto">{options.map((item) => <Checkbox key={item.spu_id} isSelected={draft.includes(item.spu_id)} isDisabled={disabled} onChange={(checked) => { void change(checked ? [...draft, item.spu_id] : draft.filter((id) => id !== item.spu_id)); }}><Checkbox.Content className="min-w-0 break-all"><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control>{item.spu_id} · {item.title ?? '无标题'} · {item.status ?? '未知状态'}</Checkbox.Content></Checkbox>)}</div></fieldset>}
    {focused && !canWrite && <p>当前为只读权限；可浏览关注商品，修改需要 readwrite。</p>}
    {forbidden && <p role="alert">服务端拒绝修改此店铺的关注清单；重新读取事实不会解除写权限限制。</p>}
    <ReadToast loading={searching} title="正在搜索商品…" />
    <ReadToast loading={loading} title="正在读取完整关注清单…" />
    {!needsCheck && <ReadToast title="SPU 选择提示" error={notice} />}
    {focused && needsCheck && !notice && <Button variant="secondary" isDisabled={busy || cooldown} onPress={() => { if (performance.now() >= notBefore.current) setRevision((value) => value + 1); }}>重新读取关注事实</Button>}
    {focused && needsCheck && notice && <ReadToast title="关注清单需要核对" error={notice} blocked={busy || cooldown}
      retry={() => { if (performance.now() >= notBefore.current) setRevision((value) => value + 1); }} retryLabel="重新读取关注事实" />}
  </section>;
}

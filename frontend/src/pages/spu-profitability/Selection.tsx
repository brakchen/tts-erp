import { ReadToast } from '../../shared/read-toast';
import { useEffect, useRef, useState } from 'react';
import { Button, Checkbox, Input, Tag, TagGroup, TextField } from '@heroui/react';
import { ApiError, requestJson, scheduleReadDelay } from '../../shared/api/client';
import { parseIdentityJson } from '../../shared/api/identity-json';
import { withinRequestLifetime } from '../../shared/api/request-lifetime';
import { resolveProducts } from './useFocusedSpus';
import { decodeOptions, type Option } from './contracts';
import { parseIds } from './query';
import { useOperationToast } from '../../shared/operation-toast';
import { NoticeToast } from '../../shared/notice-toast';

export default function Selection({ root, shopPk, blocked, fence, applied, onApply, keyword }: {
  root: string; shopPk: string; keyword?: string; blocked: boolean; fence: { current: number }; applied: string[];
  onApply: (ids: string[], keyword?: string) => void;
}) {
  const [draft, setDraft] = useState<string[]>(applied); const [choices, setChoices] = useState<Option[]>([]);
  const [query, setQuery] = useState(keyword ?? '');
  const [searching, setSearching] = useState(false);
  const [busy, setBusy] = useState(false); const [notice, setNotice] = useState('');
  const notify = useOperationToast();
  const [cooldown, setCooldown] = useState(() => performance.now() < fence.current);
  const lifetime = useRef<AbortController | undefined>(undefined); const pending = useRef(false); const cancelDelay = useRef<(() => void) | undefined>(undefined);
  const notBefore = fence;
  const resolveController = useRef<AbortController | undefined>(undefined); const resolveGeneration = useRef(0);
  function cancelResolution() { resolveGeneration.current += 1; resolveController.current?.abort(); resolveController.current = undefined; pending.current = false; setBusy(false); }
  function hold(error: unknown) { if (error instanceof ApiError && error.retryAfter) { notBefore.current = Math.max(notBefore.current, performance.now() + error.retryAfter * 1000); setCooldown(true); cancelDelay.current?.(); cancelDelay.current = scheduleReadDelay(() => setCooldown(false), notBefore.current - performance.now()); } }
  const holdRef = useRef(hold); holdRef.current = hold;
  const optionsPath = '/v2/commerce/channel-product-options';
  useEffect(() => { setDraft(applied); }, [applied]);
  // biome-ignore lint/correctness/useExhaustiveDependencies: root 与 shopPk 变化（切换数据根或店铺）时需要重建 AbortController 并重排冷却计时；notBefore 是 ref 对象，current 不响应式，不能放进依赖数组
  useEffect(() => {
    const controller = new AbortController(); lifetime.current = controller; pending.current = false;
    const cooling = performance.now() < notBefore.current;
    if (cooling) cancelDelay.current = scheduleReadDelay(() => setCooldown(false), notBefore.current - performance.now());
    return () => { controller.abort(); resolveController.current?.abort(); cancelDelay.current?.(); };
  }, [root, shopPk]);
  // biome-ignore lint/correctness/useExhaustiveDependencies: notBefore 是 ref 对象，current 不响应式，不能放进依赖数组
  useEffect(() => {
    setSearching(false);
    if (!shopPk || !query.trim() || busy || performance.now() < notBefore.current) return;
    const controller = new AbortController(); const timer = setTimeout(() => {
      setSearching(true);
      const params = new URLSearchParams({ shop_pk: shopPk, q: query, limit: '50' });
      void withinRequestLifetime(controller, (signal) => requestJson<unknown>(root, `${optionsPath}?${params}`, { signal }, parseIdentityJson)).then(({ data }) => {
        const result = decodeOptions(data); if (!controller.signal.aborted) setChoices((old) => [...new Map([...old.filter((item) => draft.includes(item.spu_id)), ...result].map((item) => [item.spu_id, item])).values()]);
      }).catch((error: unknown) => { if (!controller.signal.aborted) { holdRef.current(error); notify.failure('商品搜索失败', error instanceof Error ? error.message : undefined); } })
        .finally(() => { if (!controller.signal.aborted) setSearching(false); });
    }, 250);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [root, shopPk, query, draft, busy, notify]);
  async function change(next: string[]): Promise<boolean> {
    if (pending.current || cooldown || blocked || performance.now() < notBefore.current) return false;
    if (next.length > 100) { notify.warning('最多选择 100 个 SPU'); return false; }
    setDraft(next); setNotice(''); return true;
  }
  async function resolveIds(ids: string[], pasted = false) {
    if (disabled || pending.current || performance.now() < notBefore.current) return;
    const maximum = 100;
    const next = [...new Set([...draft, ...ids])]; if (!ids.length || ids.length > maximum || (next.length > maximum)) { notify.warning(`一次最多 ${maximum} 个 SPU，含已选项`); return; }
    if (pasted) setQuery(ids.join(', '));
    pending.current = true; setBusy(true); const scope = lifetime.current; const found: Option[] = [];
    const controller = new AbortController(); resolveController.current?.abort(); resolveController.current = controller; const generation = ++resolveGeneration.current;
    const cancel = () => controller.abort(); scope?.signal.addEventListener('abort', cancel, { once: true });
    try {
      found.push(...await resolveProducts(root, shopPk, ids, controller.signal));
      if (scope?.signal.aborted || controller.signal.aborted || generation !== resolveGeneration.current) return;
      const returned = new Set(found.map((item) => item.spu_id)); const missing = ids.filter((id) => !returned.has(id));
      setChoices((old) => [...new Map([...old, ...found].map((item) => [item.spu_id, item])).values()]); pending.current = false; setBusy(false);
      const saved = await change([...new Set([...draft, ...ids.filter((id) => returned.has(id))])]);
      if (!saved || scope?.signal.aborted || controller.signal.aborted || generation !== resolveGeneration.current) return;
      if (returned.size) setQuery('');
      if (missing.length && (pasted || returned.size)) notify.warning('部分 SPU 未添加', `未添加当前店铺无法确认的 SPU：${missing.join('、')}`);
    } catch (error: unknown) { if (!scope?.signal.aborted && !controller.signal.aborted && generation === resolveGeneration.current) { hold(error); setNotice(error instanceof Error ? error.message : '批量解析失败'); } }
    finally { scope?.signal.removeEventListener('abort', cancel); if (!scope?.signal.aborted && generation === resolveGeneration.current) { pending.current = false; setBusy(false); resolveController.current = undefined; } }
  }
  const disabled = !shopPk || busy || cooldown || blocked;
  const unapplied = (draft.length !== applied.length || draft.some((id) => !applied.includes(id)));
  const selected = draft.map((id) => choices.find((item) => item.spu_id === id) ?? { spu_id: id, title: null, status: null });
  const options = [...new Map([...selected, ...choices].map((item) => [item.spu_id, item])).values()];
  return <section aria-label="SPU 范围" className="erp-spu-selection space-y-3">
    <div className="erp-spu-selection-heading">
      <h2 className="erp-section-heading">{'SPU 范围'}</h2>
      <TextField className="erp-spu-selection-search" value={query} onChange={setQuery} aria-label="按 SPU ID / 标题搜索" isDisabled={disabled && !busy} isReadOnly={busy}>
        <fieldset id="spu-selection-field" className="erp-spu-selection-field" aria-label="SPU 搜索与已选标签">
          {selected.length > 0 && <TagGroup aria-label={'已选 SPU 标签'} disabledKeys={disabled ? draft : []} onRemove={(keys) => { void change(draft.filter((id) => !keys.has(id))); }} size="sm">
            <TagGroup.List>{selected.map((item) => <Tag key={item.spu_id} id={item.spu_id} aria-label={item.spu_id} aria-description={item.title ?? undefined} textValue={`${item.spu_id} ${item.title ?? ''}`}>
              <span className="min-w-0 break-all" title={item.title ?? item.spu_id}>{item.spu_id}</span><Tag.RemoveButton aria-label="移除 SPU" isDisabled={disabled} />
            </Tag>)}</TagGroup.List>
          </TagGroup>}
          <Input id="spu-search-input" className="erp-spu-query-input"
            placeholder={selected.length ? undefined : '输入 SPU ID 或标题'}
            onPaste={(event) => {
              const value = event.clipboardData.getData('text').trim();
              const ids = parseIds(value);
              if (!ids.length || (!/[,，\r\n\t]/.test(value) && !ids.every((id) => /^\d+$/.test(id)))) return;
              event.preventDefault();
              void resolveIds(ids, true);
            }}
            onKeyDown={(event) => {
              if (event.key !== 'Enter' || event.nativeEvent.isComposing) return;
              const ids = parseIds(event.currentTarget.value);
              if (!ids.length) return;
              event.preventDefault();
              if (ids.every(id => /^\d+$/.test(id)) || /[,，]/.test(query)) void resolveIds(ids);
              else onApply(draft, draft.length ? '' : query.trim());
            }} />
        </fieldset>
      </TextField>
      <div className="flex flex-wrap items-center gap-2"><Button id="btn-spu-apply" className={unapplied ? 'erp-spu-apply-pending' : undefined} isDisabled={disabled} onPress={() => {
        const value = query.trim();
        if (!draft.length && /^\d+$/.test(value)) { setQuery(''); setDraft([value]); onApply([value]); }
        else onApply(draft, draft.length ? '' : value);
      }}>查询</Button><Button id="btn-spu-clear" variant="secondary" isDisabled={!shopPk || cooldown || blocked} onPress={() => { cancelResolution(); setDraft([]); setQuery(''); setNotice(''); onApply([]); }}>清空</Button><NoticeToast source="spu-selection-draft" title={unapplied ? '有未应用的 SPU 选择，点击查询生效' : ''} tone="warning" timeout={0} /></div>
    </div>
    {query.trim() && <fieldset id="filter-spu-ids" aria-label="批量选择 SPU" disabled={disabled} className="space-y-2"><legend className="sr-only">搜索结果</legend><div className="max-h-48 space-y-2 overflow-y-auto">{options.map((item) => <Checkbox key={item.spu_id} isSelected={draft.includes(item.spu_id)} isDisabled={disabled} onChange={(checked) => { void change(checked ? [...draft, item.spu_id] : draft.filter((id) => id !== item.spu_id)); }}><Checkbox.Content className="min-w-0 break-all"><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control>{item.spu_id} · {item.title ?? '无标题'} · {item.status ?? '未知状态'}</Checkbox.Content></Checkbox>)}</div></fieldset>}
    <ReadToast loading={searching} title="正在搜索商品…" />
    <ReadToast title="SPU 选择提示" error={notice} />
  </section>;
}

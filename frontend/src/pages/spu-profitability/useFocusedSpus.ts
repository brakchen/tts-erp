import { useEffect, useRef, useState } from 'react';
import { ApiError, requestJson } from '../../shared/api/client';
import { parseIdentityJson } from '../../shared/api/identity-json';
import { withinRequestLifetime } from '../../shared/api/request-lifetime';
import { array, decodeOptions, identity, record, type Option } from './contracts';
import { ALL_SHOPS } from './query';

type Change = { shop: string; id: string; active: boolean; version: string };
const endpoint = (shop: string) => '/v2/reporting/focused-spus/' + shop;
function read(root: string, path: string, signal: AbortSignal) {
  return withinRequestLifetime(new AbortController(), child => requestJson<unknown>(root, path, {signal: child}, parseIdentityJson), signal);
}

export async function resolveProducts(root: string, shop: string, ids: string[], signal: AbortSignal) {
  const found: Option[] = [];
  for (let i = 0; i < ids.length; i += 25) {
    const params = new URLSearchParams({shop_pk: shop, spu_ids: ids.slice(i, i + 25).join(','), limit: '25'});
    found.push(...decodeOptions((await read(root, '/v2/commerce/channel-product-options?' + params, signal)).data));
  }
  return found;
}

async function members(root: string, shop: string, signal: AbortSignal) {
  for (let attempt = 0; attempt < 2; attempt++) {
    const result = new Map<string, Option>();
    let offset = 0;
    let total: number | undefined;
    do {
      const page = record((await read(root, endpoint(shop) + '?limit=500&offset=' + offset, signal)).data);
      if (identity(page.shopPk) !== shop || typeof page.total !== 'number' || !Number.isSafeInteger(page.total) || page.total < 0) throw new Error('名单格式有误');
      if (total !== undefined && total !== page.total) break;
      total = page.total;
      const rows = array(page.items);
      for (const raw of rows) {
        const row = record(raw);
        const id = identity(row.spuId);
        result.set(id, {spu_id: id, title: typeof row.title === 'string' ? row.title : null, status: null});
      }
      offset += rows.length;
      if (offset === total && result.size === total) return result;
      if (!rows.length || offset !== result.size) break;
    } while (offset < total);
  }
  throw new Error('关注清单在读取期间发生变化，请重新读取');
}

export function useFocusedSpus(root: string, shop: string, writable: boolean, refresh: () => void, fence: {current: number}) {
  const [openShop, setOpenShop] = useState('');
  const open = !!openShop;
  const managedShop = openShop === ALL_SHOPS ? '' : openShop;
  function selectShop(next: string) {
    if (next === openShop) return;
    setList(undefined); setNotice(''); setUndo(undefined);
    if (!uncertain) setError('');
    setOpenShop(next);
  }
  const setOpen = (next: boolean) => {
    if (next) selectShop(uncertain || shop);
    else setOpenShop('');
  };
  const [version, setVersion] = useState(0);
  const [list, setList] = useState<Map<string, Option>>();
  const [error, setError] = useState('');
  const [owner, setOwner] = useState(shop);
  const [notice, setNotice] = useState('');
  const [undo, setUndo] = useState<Change>();
  const [uncertain, setUncertain] = useState('');
  const [denied, setDenied] = useState<ReadonlySet<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [cooling, setCooling] = useState(false);
  const lifetime = useRef<AbortController | undefined>(undefined);
  const pending = useRef(false);
  useEffect(() => {
    const controller = new AbortController();
    setOwner(shop); lifetime.current = controller;
    pending.current = false;
    setList(undefined); setError(''); setOpenShop(''); setUndo(undefined);
    setUncertain(''); setDenied(new Set()); setBusy(false); setNotice('');
    return () => controller.abort();
  }, [shop]);
  useEffect(() => {
    if (!undo) return;
    const timeout = setTimeout(() => setUndo(undefined), 5000);
    return () => clearTimeout(timeout);
  }, [undo]);
  function hold(reason: unknown) {
    if (reason instanceof ApiError && reason.retryAfter) {
      fence.current = Math.max(fence.current, performance.now() + reason.retryAfter * 1000);
      setCooling(true);
    }
  }
  const holdRef = useRef(hold);
  holdRef.current = hold;
  useEffect(() => {
    if (!cooling) return;
    const timer = setTimeout(() => setCooling(false), Math.max(0, fence.current - performance.now()));
    return () => clearTimeout(timer);
  }, [cooling, fence]);
  const readShop = uncertain || managedShop;
  // biome-ignore lint/correctness/useExhaustiveDependencies: version 是手动刷新与重试计数，变化时需要重新读取关注清单；fence 是 ref 对象，current 不响应式，不能放进依赖数组
  useEffect(() => {
    if (!readShop) return;
    const controller = new AbortController();
    setList(undefined); setError('');
    if (performance.now() < fence.current) { setError('服务端冷却中，请稍后重试'); return; }
    void members(root, readShop, controller.signal).then(items => {
      if (!controller.signal.aborted) { setList(items); setUncertain(''); }
    }).catch(reason => {
      if (!controller.signal.aborted) { holdRef.current(reason); setError('关注清单读取失败'); }
    });
    return () => controller.abort();
  }, [root, readShop, version]);
  const disabled = !writable || busy || !!uncertain || denied.has(managedShop || shop) || cooling || (open && !list);
  async function save(addSpuIds: string[], removeSpuIds: string[], single = false, undoIfUpdatedAt?: string, target = managedShop || shop) {
    const signal = lifetime.current?.signal;
    if (!target || target === ALL_SHOPS || denied.has(target) || !signal || signal.aborted || disabled || pending.current || performance.now() < fence.current) return;
    pending.current = true; setBusy(true); setUndo(undefined); setNotice('');
    try {
      const {data} = await withinRequestLifetime(new AbortController(), child => requestJson<unknown>(root, endpoint(target), {
        method:'PATCH', signal:child, body:JSON.stringify({addSpuIds, removeSpuIds, undoIfUpdatedAt}),
      }, parseIdentityJson), signal);
      if (signal.aborted) return;
      const result = record(data);
      if (identity(result.shopPk) !== target) throw new Error();
      const changes = array(result.changes).map(raw => {
        const item = record(raw);
        const id = identity(item.spuId);
        if (typeof item.active !== 'boolean' || !(item.active ? addSpuIds : removeSpuIds).includes(id)
            || typeof item.updatedAt !== 'string' || !item.updatedAt) throw new Error();
        return {shop: target, id, active: item.active, version: item.updatedAt};
      });
      if (single && changes.length === 1) setUndo(changes[0]);
      setNotice(changes.length ? '关注清单已更新' : '关注清单没有变化');
      return changes.length;
    } catch (reason) {
      if (signal.aborted) return;
      hold(reason);
      if (reason instanceof ApiError && reason.status === 403) { setDenied(old => new Set(old).add(target)); setNotice('服务端拒绝修改此店铺的关注清单'); }
      else {
        setNotice(reason instanceof ApiError && reason.status === 409 ? '关注已被修改，撤销未生效' : '保存结果待核对，请检查最新关注清单');
        setUncertain(target);
      }
    } finally {
      if (!signal.aborted) {
        pending.current = false; setBusy(false); setList(undefined); setVersion(n => n + 1); refresh();
      }
    }
  }
  return {open, setOpen, managedShop, selectShop, uncertain, denied, list, error: owner === shop ? error : '', notice: owner === shop ? notice : '',
    busy: owner === shop && busy, disabled, hold, cooling, retry: () => setVersion(n => n + 1), save,
    toggle: (id: string, active: boolean, target?: string) => save(active ? [] : [id], active ? [id] : [], true, undefined, target),
    undo: owner === shop && undo ? () => save(undo.active ? [] : [undo.id], undo.active ? [undo.id] : [], false, undo.version, undo.shop) : undefined};
}

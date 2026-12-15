import { useEffect, useRef, useState } from 'react';
import { ApiError, requestJson } from '../../shared/api/client';
import { parseIdentityJson } from '../../shared/api/identity-json';
import { withinRequestLifetime } from '../../shared/api/request-lifetime';
import { array, identity, record } from './contracts';

interface Change { spuId: string; active: boolean; updatedAt: string }
export async function patchFocus(root: string, shop: string, add: string[], remove: string[], stamp?: string) {
  const {data} = await withinRequestLifetime(new AbortController(), signal =>
    requestJson<unknown>(root, '/v2/reporting/focused-spus/' + shop, {
      method: 'PATCH', signal, body: JSON.stringify({addSpuIds:add,removeSpuIds:remove,undoIfUpdatedAt:stamp}),
    }, parseIdentityJson));
  const result = record(data);
  if (identity(result.shopPk) !== shop) throw new Error('保存店铺不符');
  return array(result.changes).map(item => {
    const row = record(item);
    const spuId = identity(row.spuId);
    if (typeof row.active !== 'boolean' || !(row.active ? add : remove).includes(spuId) ||
        typeof row.updatedAt !== 'string' || !row.updatedAt) throw new Error('保存结果不完整');
    return {spuId,active:row.active,updatedAt:row.updatedAt};
  });
}

export function useFocusedSpus(root: string, shop: string, refresh: () => void) {
  const [busy,setBusy] = useState(false);
  const [denied,setDenied] = useState(false);
  const [undo,setUndo] = useState<Change>();
  const [notice,setNotice] = useState('');
  const generation = useRef(0);
  const pending = useRef(false);
  const expires = useRef(0);
  const retryAt = useRef(0);
  useEffect(() => {
    pending.current = false;
    setUndo(undefined); setNotice(''); setBusy(false); setDenied(false);
    return () => { generation.current++; };
  }, [shop,root]);
  useEffect(() => {
    if (!undo) return;
    const timer = setTimeout(() => setUndo(undefined), 5000);
    return () => clearTimeout(timer);
  }, [undo]);
  async function save(add: string[], remove: string[], mode: 'single'|'batch'|'manager'|'undo', stamp?: string) {
    if (!shop || denied || pending.current) return;
    if (performance.now() < retryAt.current) { setNotice('请求频繁，请稍后重试'); return; }
    if (add.length + remove.length > 500) { setNotice('每次最多修改 500 个商品，请分批操作'); return; }
    const current = generation.current;
    pending.current = true; setBusy(true); setUndo(undefined); setNotice('');
    try {
      const changes = await patchFocus(root,shop,add,remove,stamp);
      if (current !== generation.current) return;
      if (mode === 'single' && changes.length === 1) {
        expires.current = performance.now()+5000;
        setUndo(changes[0]);
      }
      setNotice(mode === 'batch' ? `本店共享名单新增 ${changes.length} 个，已关注 ${add.length-changes.length} 个` :
        mode === 'undo' ? '已撤销' : changes.length ? '本店共享名单已更新' : '关注状态未变化');
      refresh();
      return changes;
    } catch (error) {
      if (current !== generation.current) return;
      if (error instanceof ApiError && error.retryAfter) retryAt.current = performance.now()+1000*error.retryAfter;
      if (error instanceof ApiError && error.status === 403) setDenied(true);
      setNotice(error instanceof ApiError && error.status === 409 ? '关注状态已变化，已重新查询' : '保存结果待核对，正在重新查询');
      refresh();
      if (mode === 'manager') throw error;
    } finally {
      if (current === generation.current) { pending.current=false; setBusy(false); }
    }
  }
  return {busy,denied,notice,save,undo:undo ? () => {
    if (performance.now() >= expires.current) { setUndo(undefined); return; }
    void save(undo.active ? [] : [undo.spuId],undo.active ? [undo.spuId] : [],'undo',undo.updatedAt);
  } : undefined};
}

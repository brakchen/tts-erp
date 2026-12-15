import { useEffect, useState } from 'react';
import { ApiError, requestJson } from '../../shared/api/client';
import shapes from './shape.json';
import type * as F from './contracts';

export type Resources = {
  bootstrap: F.Bootstrap;
  overview: F.Overview;
  payouts: F.PayoutList;
  statements: F.StatementList;
  transactions: F.TransactionList;
  orders: F.OrderList;
  components: F.ComponentList;
  lookup: F.HitList;
  payout: F.PayoutDetail;
  statement: F.StatementDetail;
  transaction: F.TransactionDetail;
  order: F.OrderDetail;
};
export type Query = Record<string, string>;
const models: Record<keyof Resources, keyof typeof shapes> = {
  bootstrap: 'Bootstrap',
  overview: 'Overview',
  payouts: 'PayoutList',
  statements: 'StatementList',
  transactions: 'TransactionList',
  orders: 'OrderList',
  components: 'ComponentList',
  lookup: 'HitList',
  payout: 'PayoutDetail',
  statement: 'StatementDetail',
  transaction: 'TransactionDetail',
  order: 'OrderDetail',
};
const types: Record<string, Record<string, string>> = shapes;
export function valid(type: string, value: unknown): boolean {
  if (type.endsWith('?')) return value === null || valid(type.slice(0, -1), value);
  if (type.endsWith('[]')) return Array.isArray(value) && value.every((x) => valid(type.slice(0, -2), x));
  if (types[type])
    return (
      !!value &&
      typeof value === 'object' &&
      Object.entries(types[type]).every(([key, t]) => valid(t, (value as Record<string, unknown>)[key]))
    );
  if (type === 'Count') return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
  if (type === 'Bool') return typeof value === 'boolean';
  return typeof value === 'string' && (type !== 'Money' || /^-?\d+\.\d{4}$/.test(value));
}
export function path(resource: string, q: Query) {
  const p = new URLSearchParams(Object.entries(q).filter(([, v]) => !!v));
  p.sort();
  return '/v2/finance/' + resource + (p.size ? '?' + p : '');
}
type Read<T> = { key: string; data?: T; error?: string; until?: number };
const errors: Record<number, string> = {
  401: '登录已失效',
  403: '无财务权限',
  404: '记录不可见',
  409: '数据范围已改变，请刷新',
  422: '请检查筛选参数和日期范围',
  429: '请求过于频繁',
  503: '服务暂不可用',
};
export function useFinance<K extends keyof Resources>(
  root: string,
  k: K,
  q: Query | null,
  revision: number,
  onDenied?: () => void,
) {
  const url = q ? path(k, q) : '';
  const key = JSON.stringify([root, url, revision]);
  const [state, set] = useState<Read<Resources[K]>>({ key: '' });
  useEffect(() => {
    set({ key });
    if (!url) return;
    const controller = new AbortController();
    const signal = controller.signal;
    requestJson<unknown>(root, url, { signal })
      .then(({ data }) => {
        if (signal.aborted) return;
        if (!valid(models[k], data)) throw Error('schema');
        set({ key, data: data as Resources[K] });
      })
      .catch((e) => {
        if (signal.aborted) return;
        if (e instanceof ApiError && [401, 403].includes(e.status)) onDenied?.();
        const error =
          e instanceof ApiError
            ? (errors[e.status] || '读取失败') + (e.requestId ? ' · ' + e.requestId : '')
            : '网络或数据格式异常';
        const seconds = e instanceof ApiError ? (e.retryAfter ?? (e.status === 429 ? 30 : 0)) : 0;
        set({ key, error, until: Date.now() + seconds * 1000 });
      });
    return () => controller.abort();
  }, [key, url, root, k, onDenied]);
  return state.key === key ? state : { key };
}
export function amount(v: string | null) {
  if (v === null) return '—';
  const [int, decimal] = v.split('.');
  const digits = decimal?.replace(/0+$/, '');
  return int.replace(/\B(?=(\d{3})+(?!\d))/g, ',') + (digits ? '.' + digits : '');
}
export function shift(day: string, n: number) {
  const d = new Date(day + 'T00:00:00Z');
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}
export const day = (v: string | null) =>
  v ? new Date(Date.parse(v) + 7 * 3600000).toISOString().slice(0, 10) : '—';
export const labels: Query = {
  PAID: '已付款',
  PROCESSING: '处理中',
  FAILED: '付款失败',
  OTHER: '其他',
  UNKNOWN: '未知',
  LINKED: '已关联',
  WAITING: '等待匹配',
  NO_REFERENCE: '无打款号',
  MATCH: '一致',
  NO_BILLS: '无账单',
  AMOUNT_MISMATCH: '金额不符',
  MISSING_AMOUNT: '金额缺失',
  CURRENCY_MISMATCH: '币种不符',
  INCOMPARABLE: '不可比',
  BILL_ISSUE: '明细异常',
  UNVERIFIED: '待核验',
  COUNT_MISMATCH: '笔数不符',
  NO_DETAILS: '无明细',
  MIXED: '部分付款',
  INCOMPLETE: '不完整',
  ORDER: '订单',
  STATEMENT: '账单',
  TRANSACTION: '流水',
  PAYOUT: '打款',
  PLATFORM_REIMBURSEMENT: '平台赔付',
  LOGISTICS_REIMBURSEMENT: '物流赔付',
  NET: '净额',
  BRIDGE: '公式项',
  DETAIL: '明细项',
};
export const label = (v: string) => labels[v] || v;

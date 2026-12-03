import { isLosslessNumber } from 'lossless-json';
import { record } from './contracts';
import { parseObject } from './json';

export const enumMapKey = 'ui.enum_map.v1';
export interface EnumEntry { enumType: string; enumValue: string; labelZh: string; sortOrder: number }
export interface EnumRemoval { entry: EnumEntry; index: number }
export const enumCategories: Record<string, string> = { order_status: '订单状态', case_type: '售后类型', case_status: '售后状态', settle_component: '结算组件', cost_source: '成本来源', shipment_status: '物流状态', column_header: '表头翻译' };
export const enumCategoryName = (key: string) => Object.hasOwn(enumCategories, key) ? `${enumCategories[key]}（${key}）` : key;
// React Aria incorporates collection keys into DOM IDs used by label selectors.
export const enumIdentity = (entry: Pick<EnumEntry, 'enumType' | 'enumValue'>) => encodeURIComponent(JSON.stringify([entry.enumType, entry.enumValue]));

/** Bounded display-order metadata only; publication validation belongs to Python. */
export function parseEnumOrder(value: unknown): number {
  const raw = isLosslessNumber(value) ? value.value : String(value);
  if (!/^\d+$/.test(raw)) throw Error('排序必须是非负整数');
  const numeric = Number(raw);
  if (!Number.isSafeInteger(numeric) || numeric > 2_147_483_647) throw Error('排序不能超过 2147483647');
  return numeric;
}
export function decodeEnumEntries(text: string): EnumEntry[] {
  const payload = parseObject(text);
  if (Object.keys(payload).length !== 1 || !Array.isArray(payload.entries)) throw Error('枚举配置格式不正确');
  return payload.entries.map((entry: unknown) => {
    if (!record(entry) || Object.keys(entry).length !== 4 || typeof entry.enumType !== 'string' || typeof entry.enumValue !== 'string' || typeof entry.labelZh !== 'string') throw Error('枚举配置格式不正确');
    return { enumType: entry.enumType, enumValue: entry.enumValue, labelZh: entry.labelZh, sortOrder: parseEnumOrder(entry.sortOrder) };
  });
}

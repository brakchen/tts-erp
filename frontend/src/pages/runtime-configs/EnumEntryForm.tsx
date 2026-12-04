import { useState } from 'react';
import { Button, Input, Label, TextField } from '@heroui/react';
import { useOperationToast } from '../../shared/operation-toast';
import { parseEnumOrder, type EnumEntry } from './enum-map';

export default function EnumEntryForm({ entry, category, disabled, duplicate, apply, cancel, changed }: {
  entry?: EnumEntry; category: string; disabled: boolean;
  duplicate: (entry: EnumEntry) => boolean; apply: (entry: EnumEntry) => void; cancel: () => void; changed: () => void;
}) {
  const [draft, setDraft] = useState({ enumType: entry?.enumType ?? category, enumValue: entry?.enumValue ?? '', labelZh: entry?.labelZh ?? '', sortOrder: String(entry?.sortOrder ?? 0) });
  const [invalid, setInvalid] = useState<string>();
  const feedback = useOperationToast();
  const fields = [ ['enumType', '分类', 64], ['enumValue', '英文值', 128], ['labelZh', '中文标签', 256], ['sortOrder', '排序', 10] ] as const;
  return <form aria-label="枚举草稿条目" className="space-y-3" onSubmit={(event) => {
    event.preventDefault(); if (disabled) return;
    for (const [field, label, max] of fields) {
      // Python/JSON Schema count Unicode code points, not UTF-16 code units.
      if (!draft[field].length || [...draft[field]].length > max) { setInvalid(field); feedback.warning(`${label}不能为空或超出长度限制`); return; }
    }
    let sortOrder: number;
    try { sortOrder = parseEnumOrder(draft.sortOrder); } catch (error) { setInvalid('sortOrder'); feedback.warning((error as Error).message); return; }
    const candidate = { ...draft, sortOrder };
    if (!entry && duplicate(candidate)) { setInvalid('enumValue'); feedback.warning('该分类与英文值已存在，请编辑已有映射'); return; }
    apply(candidate);
  }}>
    {fields.map(([field, label, max]) => <TextField key={field} value={draft[field]} isRequired isDisabled={disabled} isReadOnly={Boolean(entry) && (field === 'enumType' || field === 'enumValue')} isInvalid={invalid === field}
      onChange={(value) => { changed(); setInvalid(undefined); feedback.dismiss(); setDraft((previous) => ({ ...previous, [field]: value })); }}>
      <Label>{label}</Label><Input autoComplete="off" maxLength={field === 'sortOrder' ? max : undefined} inputMode={field === 'sortOrder' ? 'numeric' : undefined} />
    </TextField>)}
    <p className="text-sm text-muted">应用后仅修改当前工作副本，确认发布后才会生效。</p>
    <div className="flex flex-wrap gap-3"><Button type="submit" isDisabled={disabled}>应用到草稿</Button><Button type="button" variant="secondary" isDisabled={disabled} onPress={cancel}>取消</Button></div>
  </form>;
}

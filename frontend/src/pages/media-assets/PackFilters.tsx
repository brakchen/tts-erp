import { useEffect, useState } from 'react';
import { Button, Input, Label, TextField } from '@heroui/react';
import { decodeTags } from './contracts';
import { MediaSelect, ReadStatus, useMediaRead } from './media-ui';
import type { PackFilterValues } from './media-location';

export type { PackFilterValues };

export default function PackFilters({ root, values, onChange, revision = 0 }: {
  root: string;
  values: PackFilterValues;
  onChange: (values: PackFilterValues) => void;
  revision?: number | string;
}) {
  const [draft, setDraft] = useState(values);
  const categories = useMediaRead(root, '/packs/categories', decodeTags, revision);
  useEffect(() => setDraft(values), [values]);
  const options = [
    { value: '', label: '全部分类' },
    ...(categories.data ?? []).map((category) => ({ value: category, label: category })),
  ];
  return <>
    <form className="media-filters" aria-label="素材包筛选" onSubmit={(event) => {
      event.preventDefault();
      onChange({ keyword: draft.keyword.trim(), category: draft.category });
    }}>
      <TextField value={draft.keyword} onChange={(keyword) => setDraft((current) => ({ ...current, keyword }))}>
        <Label>搜索素材包</Label><Input placeholder="分类或模板名称" maxLength={120} />
      </TextField>
      <MediaSelect label="分类" value={draft.category} options={options}
        onChange={(category) => setDraft((current) => ({ ...current, category }))} />
      <Button type="submit" variant="secondary">查询</Button>
    </form>
    <ReadStatus title="分类列表" loading={categories.loading} error={categories.error} onRetry={categories.retry} />
  </>;
}

import { useEffect, useMemo, useState } from 'react';
import { Button, Disclosure, Input, Label, ListBox, Modal, Select, Table, TextField, toast } from '@heroui/react';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import EnumEntryForm from './EnumEntryForm';
import { decodeEnumEntries, enumCategories, enumCategoryName, enumIdentity, type EnumEntry, type EnumRemoval } from './enum-map';
import { stringifyRuntime } from './json';

/** A view over the runtime workflow's text; this component never sends requests. */
export default function EnumMapEditor({ text, readOnly = false, disabled, onChange, onDirty, removals = [], onRemovals }: {
  text: string; readOnly?: boolean; disabled: boolean; onChange?: (text: string) => void; onDirty?: (dirty: boolean) => void;
  removals?: EnumRemoval[]; onRemovals?: (value: EnumRemoval[]) => void;
}) {
  const [category, setCategory] = useState('');
  const [query, setQuery] = useState('');
  const [dialog, setDialog] = useState<{ entry?: EnumEntry }>();
  const [modalDirty, setModalDirty] = useState(false);
  const decoded = useMemo(() => { try { return { entries: decodeEnumEntries(text), invalid: false }; } catch { return { entries: [] as EnumEntry[], invalid: true }; } }, [text]);
  useEffect(() => {
    if (!decoded.invalid) return;
    const id = toast.danger('枚举配置格式不正确', { description: '请核对完整内容或带入有效历史版本。', timeout: 0 });
    return () => toast.close(id);
  }, [decoded.invalid]);
  useEffect(() => { onDirty?.(modalDirty); return () => onDirty?.(false); }, [modalDirty, onDirty]);
  const categories = [...new Set([...Object.keys(enumCategories), ...decoded.entries.map((entry) => entry.enumType)])];
  const search = query.toLocaleLowerCase();
  // Presentation-only filtering/order. Mutations always retain the full payload.
  const visible = decoded.entries.map((entry, index) => ({ entry, index })).filter(({ entry }) => (!category || entry.enumType === category) && `${entry.enumValue}\n${entry.labelZh}`.toLocaleLowerCase().includes(search))
    .sort((left, right) => left.entry.enumType.localeCompare(right.entry.enumType) || left.entry.sortOrder - right.entry.sortOrder || left.index - right.index);
  const writable = !readOnly && !disabled && !decoded.invalid;
  const absent = removals.filter((removed) => !decoded.entries.some((entry) => enumIdentity(entry) === enumIdentity(removed.entry)));
  function close() { setDialog(undefined); setModalDirty(false); }
  function write(entries: EnumEntry[]) { onChange?.(stringifyRuntime({ entries }, 2)); }
  return <section aria-label={readOnly ? '当前生效枚举映射' : '枚举映射工作副本'} className="space-y-4 min-w-0">
    <div className="flex flex-wrap items-end gap-3">
      <Select className="min-w-64" value={category} onChange={(key) => setCategory(String(key ?? ''))}><Label>分类筛选</Label><Select.Trigger><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox><ListBox.Item id="" textValue="全部分类">全部分类</ListBox.Item>{categories.map((key) => <ListBox.Item key={key} id={key} textValue={enumCategoryName(key)}>{enumCategoryName(key)}</ListBox.Item>)}</ListBox></Select.Popover></Select>
      <TextField value={query} onChange={setQuery}><Label>搜索映射</Label><Input placeholder="英文值或中文标签" /></TextField>
      {!readOnly && <Button variant="secondary" isDisabled={!writable} onPress={() => { setModalDirty(false); setDialog({}); }}>新增映射</Button>}
    </div>
    <VirtualizedTable variant="secondary" className="erp-table" aria-label="枚举映射" contentClassName="erp-table-content min-w-[65rem]" scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': '枚举映射表格', tabIndex: 0 }}>
      <Table.Header className="erp-table-head"><Table.Column className="erp-table-column" isRowHeader minWidth={336}>英文值</Table.Column><Table.Column className="erp-table-column" minWidth={248}>分类</Table.Column><Table.Column className="erp-table-column" minWidth={224}>中文标签</Table.Column><Table.Column className="erp-table-column" minWidth={68}>排序</Table.Column>{!readOnly && <Table.Column className="erp-table-column" minWidth={148}>操作</Table.Column>}</Table.Header>
      <Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">{decoded.invalid ? '内容无法按表格展示' : decoded.entries.length ? '没有匹配的映射' : '暂无枚举映射'}</div>}>{visible.map(({ entry, index }) => <Table.Row key={enumIdentity(entry)} id={enumIdentity(entry)} className="erp-table-row">
        <Table.Cell className="erp-table-cell break-all">{entry.enumValue}</Table.Cell><Table.Cell className="erp-table-cell break-all">{enumCategoryName(entry.enumType)}</Table.Cell><Table.Cell className="erp-table-cell break-all">{entry.labelZh}</Table.Cell><Table.Cell className="erp-table-cell">{entry.sortOrder}</Table.Cell>
        {!readOnly && <Table.Cell className="erp-table-cell" focusMode="child"><div className="flex gap-2"><Button size="sm" variant="secondary" aria-label={`编辑 ${entry.enumType} ${entry.enumValue}`} isDisabled={!writable} onPress={() => { setModalDirty(false); setDialog({ entry }); }}>编辑</Button><Button size="sm" variant="ghost" aria-label={`移除 ${entry.enumType} ${entry.enumValue}`} isDisabled={!writable} onPress={() => {
          let originalIndex = index;
          for (const removed of [...absent].sort((left, right) => left.index - right.index)) { if (removed.index <= originalIndex) originalIndex += 1; }
          onRemovals?.([...removals.filter((row) => enumIdentity(row.entry) !== enumIdentity(entry)), { entry, index: originalIndex }]); write(decoded.entries.filter((_, i) => i !== index));
        }}>移除</Button></div></Table.Cell>}
      </Table.Row>)}</Table.Body>
    </VirtualizedTable>
    {!readOnly && absent.length > 0 && <section aria-label="待发布的移除" className="space-y-2">{absent.map((removed) => <div key={enumIdentity(removed.entry)} className="flex flex-wrap items-center gap-3"><span>已从工作副本移除 {removed.entry.enumValue}，尚未发布。</span><Button size="sm" variant="secondary" aria-label={`撤销移除 ${removed.entry.enumType} ${removed.entry.enumValue}`} isDisabled={!writable} onPress={() => {
      const entries = [...decoded.entries]; const index = removed.index - absent.filter((row) => row.index < removed.index).length;
      entries.splice(index, 0, removed.entry); write(entries); onRemovals?.(removals.filter((row) => row !== removed));
    }}>撤销移除</Button></div>)}</section>}
    <Disclosure><Disclosure.Heading><Disclosure.Trigger type="button" className="inline-flex items-center gap-2 text-left">查看完整 JSON<Disclosure.Indicator /></Disclosure.Trigger></Disclosure.Heading><Disclosure.Content><Disclosure.Body><pre className="whitespace-pre-wrap break-all">{text}</pre></Disclosure.Body></Disclosure.Content></Disclosure>
    <Modal.Backdrop isOpen={Boolean(dialog)} isDismissable={false} isKeyboardDismissDisabled><Modal.Container scroll="inside"><Modal.Dialog><Modal.Header><Modal.Heading>{dialog?.entry ? '编辑映射草稿' : '新增映射草稿'}</Modal.Heading></Modal.Header><Modal.Body>{dialog && <EnumEntryForm key={dialog.entry ? enumIdentity(dialog.entry) : 'new'} entry={dialog.entry} category={category || 'order_status'} disabled={!writable} changed={() => setModalDirty(true)} cancel={close}
      duplicate={(entry) => decoded.entries.some((row) => enumIdentity(row) === enumIdentity(entry))} apply={(entry) => { write(dialog.entry ? decoded.entries.map((row) => enumIdentity(row) === enumIdentity(dialog.entry!) ? entry : row) : [...decoded.entries, entry]); close(); }} />}</Modal.Body></Modal.Dialog></Modal.Container></Modal.Backdrop>
  </section>;
}

import { useState } from 'react';
import { Button, Chip, Dropdown, Modal } from '@heroui/react';
import type { Detail } from './contracts';
import JsonEditor from './JsonEditor';
import { stringifyRuntime } from './json';
import EnumMapEditor from './EnumMapEditor';
import { enumMapKey, type EnumRemoval } from './enum-map';

function statusChip(detail: Detail) {
  if (detail.retiredAt) return <Chip size="sm" variant="soft" color="danger">已停用</Chip>;
  if (detail.publishedVersion === null) return <Chip size="sm" variant="soft" color="warning">尚未发布</Chip>;
  return <Chip size="sm" variant="soft" color="success">已发布 v{detail.publishedVersion}</Chip>;
}

export default function ConfigWorkspace({ detail, editing, text, disabled, dirty, latest, onText, edit, save, check, history, lifecycle, loadLatest, rebase, conflict, back, backDisabled, onExternalDirty, enumRemovals, onEnumRemovals }: {
  detail: Detail; editing: boolean; text: string; disabled: boolean; dirty: boolean; latest?: Detail;
  onText: (value: string) => void; edit: () => void; save: () => void; check: () => void; history: () => void; lifecycle: () => void;
  loadLatest: () => void; rebase: () => void; conflict: boolean; back: () => void; backDisabled: boolean;
  onExternalDirty: (dirty: boolean) => void;
  enumRemovals: EnumRemoval[]; onEnumRemovals: (value: EnumRemoval[]) => void;
}) {
  const [rulesOpen, setRulesOpen] = useState(false);
  const editLabel = detail.publishedVersion === null ? '编辑配置' : detail.hasDraft ? '继续编辑草稿' : '修改配置';
  return <section className="space-y-4 min-w-0" aria-label={editing ? '修改配置' : '配置概览'}>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <p className="flex flex-wrap items-center gap-2">
        {statusChip(detail)}
        {detail.hasDraft && <Chip size="sm" variant="soft">有待发布草稿</Chip>}
        {editing && <span className="runtime-config-badge">{dirty ? '修改未保存' : '已保存草稿，尚未发布'}</span>}
      </p>
      {!editing && <div className="flex flex-wrap items-center gap-3">
        {!detail.retiredAt && <Button isDisabled={disabled} onPress={edit}>{editLabel}</Button>}
        <Button variant="secondary" isDisabled={disabled} onPress={history}>发布历史</Button>
        <Dropdown><Button variant="ghost" aria-label="更多操作" isDisabled={disabled}>更多</Button><Dropdown.Popover><Dropdown.Menu onAction={(key) => { if (key === 'rules') setRulesOpen(true); else if (key === 'lifecycle') lifecycle(); }}>
          <Dropdown.Item id="rules" textValue="校验规则">校验规则</Dropdown.Item>
          <Dropdown.Item id="lifecycle" textValue={detail.retiredAt ? '重新启用配置' : '停用配置'}>{detail.retiredAt ? '重新启用配置' : '停用配置'}</Dropdown.Item>
        </Dropdown.Menu></Dropdown.Popover></Dropdown>
      </div>}
    </div>
    {editing ? <>
      {detail.configKey === enumMapKey ? <EnumMapEditor key={`enum-${detail.configKey}`} text={text} disabled={disabled} onChange={onText} onDirty={onExternalDirty} removals={enumRemovals} onRemovals={onEnumRemovals} /> : <JsonEditor key="working-copy" label="配置内容" value={text} disabled={disabled} onChange={onText} />}
      {conflict && <div className="space-y-2"><p>此配置已被更新。请核对服务端当前内容，再决定如何处理自己的修改。</p><Button variant="secondary" isDisabled={disabled} onPress={loadLatest}>查看最新内容</Button></div>}
      {latest && <section role="region" aria-label="最新服务端内容" className="space-y-2"><h3 className="font-semibold">最新服务端内容</h3><p>已发布 {latest.publishedVersion === null ? '无' : `v${latest.publishedVersion}`}；草稿版本 {latest.draftVersion}</p><pre className="whitespace-pre-wrap break-all">{stringifyRuntime(latest.draftPayload ?? latest.publishedPayload ?? {}, 2)}</pre><Button variant="secondary" isDisabled={disabled} onPress={rebase}>保留我的内容，按最新版本重新检查</Button></section>}
    </> : detail.publishedPayload === null ? <div className="erp-panel space-y-2" aria-label="尚未发布的配置"><h3 className="font-semibold">尚未发布任何内容</h3><p className="text-muted">{detail.hasDraft ? '已保存的草稿还没有生效，点击右上角“编辑配置”继续编辑并检查发布。' : '点击右上角“编辑配置”填写内容后，检查并发布第一个版本。'}</p></div> : detail.configKey === enumMapKey ? <EnumMapEditor key="published-enums" text={stringifyRuntime(detail.publishedPayload, 2)} readOnly disabled={disabled} /> : <JsonEditor key="published-content" label="当前生效内容" readOnly value={stringifyRuntime(detail.publishedPayload, 2)} />}
    {editing && <div className="runtime-config-actions">
      <Button variant="secondary" isDisabled={backDisabled} onPress={back}>取消编辑</Button>
      <div className="flex flex-wrap gap-3"><Button variant="secondary" isDisabled={disabled || conflict} onPress={save}>暂存草稿</Button><Button isDisabled={disabled || conflict} onPress={check}>检查变更</Button></div>
    </div>}
    <Modal.Backdrop isOpen={rulesOpen} onOpenChange={setRulesOpen}><Modal.Container scroll="inside"><Modal.Dialog><Modal.CloseTrigger aria-label="关闭校验规则" /><Modal.Header><Modal.Heading>校验规则</Modal.Heading></Modal.Header><Modal.Body className="space-y-3"><p>校验规则在创建后不可修改。</p><pre className="whitespace-pre-wrap break-all">{stringifyRuntime(detail.jsonSchema, 2)}</pre></Modal.Body></Modal.Dialog></Modal.Container></Modal.Backdrop>
  </section>;
}

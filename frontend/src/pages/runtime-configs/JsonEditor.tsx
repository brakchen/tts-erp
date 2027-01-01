import { useEffect, useRef, useState } from 'react';
import { Button, Dropdown, Label, ListBox, Select, TextArea, TextField } from '@heroui/react';
import { createJSONEditor, Mode, type Content, type JSONParser } from 'vanilla-jsoneditor';
import { stringify } from 'lossless-json';
import { useOperationToast } from '../../shared/operation-toast';
import { parseRuntime, stringifyRuntime } from './json';

const parser: JSONParser = { parse: parseRuntime, stringify };
type View = 'code' | 'tree' | 'plain';
const views: [View, string][] = [['code', '代码'], ['tree', '树形'], ['plain', '纯文本']];

/** vanilla-jsoneditor 3.13.0 (ISC), https://github.com/josdejong/svelte-jsoneditor.
 * Public factory and controlled lossless text; invalid input is never repaired.
 */
export default function JsonEditor({ label, value, onChange, readOnly = false, disabled = false }: {
  label: string; value: string; onChange?: (value: string) => void; readOnly?: boolean; disabled?: boolean;
}) {
  const host = useRef<HTMLDivElement>(null);
  const editor = useRef<ReturnType<typeof createJSONEditor> | undefined>(undefined);
  const changed = useRef(onChange); changed.current = onChange;
  const locked = useRef(readOnly || disabled); locked.current = readOnly || disabled;
  const canonical = useRef(value); canonical.current = value;
  const labelRef = useRef(label); labelRef.current = label;
  const lastText = useRef(value);
  const [mode, setMode] = useState<View>('code');
  const notify = useOperationToast();
  function conversionFailed() { notify.failure('JSON 转换失败', '无效文本已保留，请先修正。'); }
  const failed = useRef(conversionFailed); failed.current = conversionFailed;

  useEffect(() => {
    if (!host.current) return;
    const instance = createJSONEditor({ target: host.current, props: {
      content: { text: canonical.current }, mode: Mode.text,
      readOnly: locked.current, ariaLabel: `${labelRef.current} 编辑器`,
      parser, validationParser: parser, mainMenuBar: false, navigationBar: true, statusBar: true, askToFormat: false,
      onChange: (content: Content) => {
        if (locked.current) return;
        const text = 'text' in content ? content.text : stringifyRuntime(content.json, 2);
        lastText.current = text; changed.current?.(text);
      },
      onError: () => failed.current(),
    } });
    editor.current = instance;
    return () => { editor.current = undefined; void instance.destroy(); };
  }, []);
  useEffect(() => {
    const instance = editor.current; if (!instance) return;
    instance.updateProps({ readOnly: readOnly || disabled });
    if (lastText.current !== value) {
      try { parseRuntime(value); } catch {
        if (mode === 'tree') { instance.updateProps({ mode: Mode.text }); setMode('code'); }
      }
      instance.updateProps({ content: { text: value } }); lastText.current = value;
    }
  }, [value, readOnly, disabled, mode]);
  function switchMode(next: View) {
    if (disabled) return;
    try {
      if (next === 'tree') parseRuntime(value);
      editor.current?.updateProps({ content: { text: value }, mode: next === 'tree' ? Mode.tree : Mode.text, readOnly });
      lastText.current = value; setMode(next);
    } catch { conversionFailed(); }
  }
  function format(space?: number) {
    if (locked.current) return;
    try { changed.current?.(stringifyRuntime(parseRuntime(value), space)); }
    catch { conversionFailed(); }
  }
  return <section aria-label={label} className="min-w-0 space-y-2">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="font-semibold">{label}</h3>
      <div className="flex items-center gap-2">
        <Select className="w-28" aria-label={`${label} 显示方式`} value={mode} isDisabled={disabled} onChange={(key) => { if (typeof key === 'string' && views.some(([value]) => value === key)) switchMode(key as View); }}>
          <Select.Trigger><Select.Value /><Select.Indicator /></Select.Trigger><Select.Popover><ListBox>{views.map(([key, name]) => <ListBox.Item key={key} id={key} textValue={name}>{name}</ListBox.Item>)}</ListBox></Select.Popover>
        </Select>
        {!readOnly && <Dropdown><Button size="sm" variant="ghost" aria-label={`${label} 工具`} isDisabled={disabled}>工具</Button><Dropdown.Popover><Dropdown.Menu onAction={(key) => format(key === 'format' ? 2 : undefined)}><Dropdown.Item id="format" textValue="格式化">格式化</Dropdown.Item><Dropdown.Item id="compact" textValue="压缩">压缩</Dropdown.Item></Dropdown.Menu></Dropdown.Popover></Dropdown>}
      </div>
    </div>
    <div ref={host} hidden={mode === 'plain'} className="runtime-config-editor min-w-0 overflow-auto" />
    {mode === 'plain' && <TextField value={value} isReadOnly={readOnly || disabled} onChange={(text) => { if (!locked.current) onChange?.(text); }}><Label>{label} JSON 文本</Label><TextArea className="runtime-config-editor w-full font-mono" spellCheck={false} /></TextField>}
  </section>;
}

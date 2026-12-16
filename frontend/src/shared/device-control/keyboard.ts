import { AndroidKeyCode } from '@yume-chan/scrcpy';

export type AgentKey = 'back' | 'home' | 'recent' | 'enter' | 'backspace' | 'delete' | 'tab' | 'escape'
  | 'up' | 'down' | 'left' | 'right' | 'cursorHome' | 'cursorEnd' | 'pageUp' | 'pageDown' | 'insert';

export const MAX_TEXT_CODEPOINTS = 300;

export function textChunks(text: string): string[] {
  if (!text) return [];
  if (text.length <= MAX_TEXT_CODEPOINTS) return [text];
  const points = Array.from(text);
  if (points.length <= MAX_TEXT_CODEPOINTS) return [text];
  const chunks: string[] = [];
  for (let start = 0; start < points.length; start += MAX_TEXT_CODEPOINTS) {
    chunks.push(points.slice(start, start + MAX_TEXT_CODEPOINTS).join(''));
  }
  return chunks;
}

export type KeyboardInput =
  | { type: 'text'; text: string }
  | { type: 'key'; key: AgentKey; code: AndroidKeyCode };

const KEYS: Record<string, { key: AgentKey; code: AndroidKeyCode }> = {
  Backspace: { key: 'backspace', code: AndroidKeyCode.Backspace },
  Delete: { key: 'delete', code: AndroidKeyCode.Delete },
  Enter: { key: 'enter', code: AndroidKeyCode.Enter },
  Tab: { key: 'tab', code: AndroidKeyCode.Tab },
  Escape: { key: 'escape', code: AndroidKeyCode.Escape },
  ArrowUp: { key: 'up', code: AndroidKeyCode.ArrowUp },
  ArrowDown: { key: 'down', code: AndroidKeyCode.ArrowDown },
  ArrowLeft: { key: 'left', code: AndroidKeyCode.ArrowLeft },
  ArrowRight: { key: 'right', code: AndroidKeyCode.ArrowRight },
  Home: { key: 'cursorHome', code: AndroidKeyCode.Home },
  End: { key: 'cursorEnd', code: AndroidKeyCode.End },
  PageUp: { key: 'pageUp', code: AndroidKeyCode.PageUp },
  PageDown: { key: 'pageDown', code: AndroidKeyCode.PageDown },
  Insert: { key: 'insert', code: AndroidKeyCode.Insert },
};

export function keyboardInput(event: Pick<KeyboardEvent,
  'key' | 'ctrlKey' | 'metaKey' | 'altKey' | 'isComposing' | 'keyCode'>): KeyboardInput | undefined {
  if (event.ctrlKey || event.metaKey || event.altKey || event.isComposing || event.keyCode === 229) return;
  const mapped = KEYS[event.key];
  if (mapped) return { type: 'key', ...mapped };
  if (Array.from(event.key).length === 1) return { type: 'text', text: event.key };
}

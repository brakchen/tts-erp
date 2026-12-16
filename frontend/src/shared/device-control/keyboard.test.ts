import { AndroidKeyCode } from '@yume-chan/scrcpy';
import { expect, it } from 'vitest';
import { keyboardInput, textChunks } from './keyboard';

function key(key: string, init: KeyboardEventInit = {}) {
  return new KeyboardEvent('keydown', { key, ...init });
}

it('实时映射普通字符和中文输入法之外的按键', () => {
  expect(keyboardInput(key('a'))).toEqual({ type: 'text', text: 'a' });
  expect(keyboardInput(key('A', { shiftKey: true }))).toEqual({ type: 'text', text: 'A' });
  expect(keyboardInput(key(' '))).toEqual({ type: 'text', text: ' ' });
  expect(keyboardInput(key('🙂'))).toEqual({ type: 'text', text: '🙂' });
  expect(keyboardInput(key('é', { shiftKey: true }))).toEqual({ type: 'text', text: 'é' });
  expect(keyboardInput(key('Backspace'))).toEqual({ type: 'key', key: 'backspace', code: AndroidKeyCode.Backspace });
  expect(keyboardInput(key('Enter'))).toEqual({ type: 'key', key: 'enter', code: AndroidKeyCode.Enter });
  expect(keyboardInput(key('Delete'))).toEqual({ type: 'key', key: 'delete', code: AndroidKeyCode.Delete });
  expect(keyboardInput(key('Tab'))).toEqual({ type: 'key', key: 'tab', code: AndroidKeyCode.Tab });
  expect(keyboardInput(key('Escape'))).toEqual({ type: 'key', key: 'escape', code: AndroidKeyCode.Escape });
  expect(keyboardInput(key('ArrowUp'))).toEqual({ type: 'key', key: 'up', code: AndroidKeyCode.ArrowUp });
  expect(keyboardInput(key('ArrowDown'))).toEqual({ type: 'key', key: 'down', code: AndroidKeyCode.ArrowDown });
  expect(keyboardInput(key('ArrowLeft'))).toEqual({ type: 'key', key: 'left', code: AndroidKeyCode.ArrowLeft });
  expect(keyboardInput(key('ArrowRight'))).toEqual({ type: 'key', key: 'right', code: AndroidKeyCode.ArrowRight });
  expect(keyboardInput(key('Home'))).toEqual({ type: 'key', key: 'cursorHome', code: AndroidKeyCode.Home });
  expect(keyboardInput(key('End'))).toEqual({ type: 'key', key: 'cursorEnd', code: AndroidKeyCode.End });
  expect(keyboardInput(key('PageUp'))).toEqual({ type: 'key', key: 'pageUp', code: AndroidKeyCode.PageUp });
  expect(keyboardInput(key('PageDown'))).toEqual({ type: 'key', key: 'pageDown', code: AndroidKeyCode.PageDown });
  expect(keyboardInput(key('Insert'))).toEqual({ type: 'key', key: 'insert', code: AndroidKeyCode.Insert });
});

it('输入法组合和浏览器快捷键不发送到手机', () => {
  expect(keyboardInput(key('n', { isComposing: true }))).toBeUndefined();
  const confirming = key('Enter');
  Object.defineProperty(confirming, 'keyCode', { value: 229 });
  expect(keyboardInput(confirming)).toBeUndefined();
  expect(keyboardInput(key('c', { ctrlKey: true }))).toBeUndefined();
  expect(keyboardInput(key('v', { metaKey: true }))).toBeUndefined();
  expect(keyboardInput(key('Tab', { altKey: true }))).toBeUndefined();
  expect(keyboardInput(key('Process'))).toBeUndefined();
});

it('按 Unicode 码点分片，每片最多 300', () => {
  expect(textChunks('')).toEqual([]);
  expect(textChunks('a'.repeat(300))).toEqual(['a'.repeat(300)]);
  const text = 'a'.repeat(299) + '🙂' + 'b'.repeat(10);
  expect(textChunks(text)).toEqual(['a'.repeat(299) + '🙂', 'b'.repeat(10)]);
  expect(textChunks(text).map((chunk) => Array.from(chunk).length)).toEqual([300, 10]);
  expect(textChunks('x'.repeat(601)).map((chunk) => chunk.length)).toEqual([300, 300, 1]);
});

it('分片不拆开 emoji 的代理对', () => {
  const text = '🙂'.repeat(301);
  const chunks = textChunks(text);
  expect(chunks).toEqual(['🙂'.repeat(300), '🙂']);
  expect(chunks.join('')).toBe(text);
  expect(chunks.every((chunk) => Array.from(chunk).length <= 300)).toBe(true);
  expect(chunks.every((chunk) => !/[\uD800-\uDBFF]$/.test(chunk) && !/^[\uDC00-\uDFFF]/.test(chunk))).toBe(true);
});

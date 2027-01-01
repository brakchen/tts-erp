import { fireEvent, render } from '@testing-library/react';
import { AndroidMotionEventAction as Action } from '@yume-chan/scrcpy';
import { useRef } from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { useRemoteInput } from './useRemoteInput';

afterEach(() => vi.useRealTimers());

type ScreenProps = Pick<Parameters<typeof useRemoteInput>[0], 'enabled' | 'agent' | 'runtime' | 'onNavigate'>;

function Screen({ enabled, agent, runtime, onNavigate }: ScreenProps) {
  const viewport = useRef<HTMLDivElement>(null);
  const keyboardInputRef = useRef<HTMLInputElement>(null);
  const input = useRemoteInput({ enabled, viewport, keyboardInputRef, agent, runtime, onNavigate });
  return <div ref={viewport} {...input.pointerProps} role="application" onKeyDown={event => { input.shortcut(event); }}>
    <canvas width={200} height={400} />
    <input ref={keyboardInputRef} />
  </div>;
}

function setup(legacy = false) {
  const stream = { touch: vi.fn(), cancel: vi.fn() };
  const injectTouch = vi.fn(async () => {});
  const agent = { current: legacy ? undefined : stream };
  const runtime = { current: legacy ? { video: { width: 200, height: 400 }, controller: { injectTouch } } : undefined };
  const navigate = vi.fn();
  const view = render(<Screen enabled agent={agent} runtime={runtime} onNavigate={navigate} />);
  const canvas = view.container.querySelector('canvas')!;
  const screen = canvas.parentElement!;
  const keyboard = view.getByRole('textbox');
  // object-fit: contain places the phone at x = 110..310, y = 20..420.
  canvas.getBoundingClientRect = () => new DOMRect(10, 20, 400, 400);
  screen.setPointerCapture = vi.fn();
  const pointer = { pointerType: 'mouse', pointerId: 7, clientX: 210, clientY: 220, button: 0 };
  return { ...stream, screen, keyboard, canvas, pointer, navigate, injectTouch, agent,
    disable: () => view.rerender(<Screen enabled={false} agent={agent} runtime={runtime} onNavigate={navigate} />), unmount: view.unmount };
}

it('只在实际画面按下，拖出边界后在边缘抬起，忽略第二根手指和迟到的丢失捕获事件', () => {
  const { screen, pointer, touch, cancel, keyboard } = setup();
  fireEvent.pointerDown(screen, { ...pointer, clientX: 20 });
  fireEvent.pointerMove(screen, pointer);
  expect(touch).not.toHaveBeenCalled();
  fireEvent.pointerDown(screen, pointer);
  expect(keyboard).toHaveFocus();
  expect(screen.setPointerCapture).toHaveBeenCalledWith(7);
  fireEvent.pointerDown(screen, { ...pointer, pointerType: 'touch', pointerId: 8 });
  fireEvent.pointerCancel(screen, { ...pointer, pointerId: 8 });
  fireEvent.pointerMove(screen, { ...pointer, clientX: 10 });
  fireEvent.pointerUp(screen, { ...pointer, clientX: 10, clientY: 800 });
  fireEvent.lostPointerCapture(screen, pointer);
  expect(touch.mock.calls).toEqual([
    ['down', 7, 210, 220], ['move', 7, 110, 220], ['up', 7, 110, 420],
  ]);
  expect(cancel).not.toHaveBeenCalled();
});

it('手机触屏不强制唤起输入法，取消、失焦、切换连接和卸载都结束手势', () => {
  const { screen, pointer, touch, cancel, keyboard, unmount } = setup();
  const finger = { ...pointer, pointerType: 'touch' };
  fireEvent.pointerDown(screen, finger);
  expect(keyboard).not.toHaveFocus();
  fireEvent.pointerCancel(screen, finger);
  fireEvent.pointerUp(screen, finger);
  fireEvent.pointerDown(screen, finger);
  fireEvent.blur(window);
  fireEvent.pointerDown(screen, finger);
  fireEvent.lostPointerCapture(screen, finger);
  fireEvent.pointerDown(screen, finger);
  unmount();
  expect(touch.mock.calls.map(([phase]) => phase)).toEqual(['down', 'down', 'down', 'down']);
  expect(cancel).toHaveBeenCalledTimes(4);
});

it('legacy 用最后一个有效像素作为边界，抬起或取消时压力归零', () => {
  const { screen, pointer, injectTouch } = setup(true);
  fireEvent.pointerDown(screen, { ...pointer, clientX: 50 });
  fireEvent.pointerDown(screen, pointer);
  fireEvent.pointerUp(screen, { ...pointer, clientX: 400, clientY: 500 });
  fireEvent.pointerDown(screen, pointer);
  fireEvent.pointerCancel(screen, pointer);
  expect(injectTouch.mock.calls).toMatchObject([
    [{ action: Action.Down, videoWidth: 200, videoHeight: 400, pointerX: 100, pointerY: 200 }],
    [{ action: Action.Up, pointerX: 199, pointerY: 399, pressure: 0, buttons: 0 }],
    [{ action: Action.Down }], [{ action: Action.Cancel, pressure: 0, buttons: 0 }],
  ]);
});

it('滚轮合成为连续滑动，不与手指抢占或叠加手势，浏览器缩放和黑边不触发', () => {
  vi.useFakeTimers();
  const { screen, pointer, touch } = setup();
  const wheel = { ...pointer, deltaY: 120 };
  fireEvent.wheel(screen, { ...wheel, ctrlKey: true });
  fireEvent.wheel(screen, { ...wheel, clientX: 25 });
  expect(touch).not.toHaveBeenCalled();
  fireEvent.pointerDown(screen, pointer);
  fireEvent.wheel(screen, wheel);
  fireEvent.pointerUp(screen, pointer);
  expect(touch).toHaveBeenCalledTimes(2);
  touch.mockClear();
  expect(fireEvent.wheel(screen, wheel)).toBe(false);
  fireEvent.wheel(screen, wheel);
  vi.advanceTimersByTime(400);
  const calls = touch.mock.calls;
  expect(calls[0][0]).toBe('down');
  expect(calls.at(-1)?.[0]).toBe('up');
  expect(calls.length).toBeGreaterThan(3);
  expect(calls.slice(1, -1).every(([phase]) => phase === 'move')).toBe(true);
  expect(calls.at(-1)?.[3]).toBeLessThan(calls[0][3]);
  expect(calls.every(([, , x, y]) => x === 210 && y >= 20 && y <= 420)).toBe(true);
});

it('滚轮滑动中禁用、切换设备或转屏，不能向新画面发送未完成手势', () => {
  vi.useFakeTimers();
  const { pointer, screen, canvas, agent, touch, cancel, disable } = setup();
  fireEvent.wheel(screen, { ...pointer, deltaX: 100 });
  canvas.width = 400;
  vi.advanceTimersByTime(400);
  expect(cancel).toHaveBeenCalledOnce();
  fireEvent.wheel(screen, { ...pointer, deltaX: 100 });
  agent.current = { touch: vi.fn(), cancel: vi.fn() };
  vi.advanceTimersByTime(400);
  expect(touch).toHaveBeenCalledTimes(2);
  expect(cancel).toHaveBeenCalledTimes(2);
  expect(agent.current.touch).not.toHaveBeenCalled();
  fireEvent.wheel(screen, { ...pointer, deltaX: 100 });
  disable();
  vi.advanceTimersByTime(400);
  fireEvent.pointerDown(screen, pointer);
  expect(agent.current.touch).toHaveBeenCalledOnce();
  expect(agent.current.cancel).toHaveBeenCalledOnce();
});

it('键鼠导航只作用于画面，跳过中文输入法、组合键和重复按键', () => {
  const { screen, pointer, keyboard, navigate, touch } = setup();
  fireEvent.pointerDown(screen, { ...pointer, button: 2 });
  fireEvent.pointerDown(screen, { ...pointer, button: 1 });
  fireEvent.keyDown(keyboard, { key: 'b', altKey: true });
  fireEvent.keyDown(keyboard, { key: 'h', altKey: true });
  fireEvent.keyDown(keyboard, { key: 'r', altKey: true });
  for (const extra of [{ isComposing: true }, { keyCode: 229 }, { ctrlKey: true }, { metaKey: true }, { shiftKey: true }, { repeat: true }]) {
    fireEvent.keyDown(keyboard, { key: 'r', altKey: true, ...extra });
  }
  expect(fireEvent.keyDown(keyboard, { key: 'ArrowLeft', altKey: true })).toBe(true);
  expect(navigate.mock.calls.flat()).toEqual(['back', 'home', 'back', 'home', 'recent']);
  expect(touch).not.toHaveBeenCalled();
});

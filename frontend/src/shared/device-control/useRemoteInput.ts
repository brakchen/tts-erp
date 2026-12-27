import {
  AndroidMotionEventAction as Action, AndroidMotionEventButton as Button, ScrcpyPointerId,
  type ScrcpyControlMessageWriter,
} from '@yume-chan/scrcpy';
import {
  useCallback, useEffect, useRef, type KeyboardEvent, type MouseEvent, type PointerEvent, type RefObject,
} from 'react';
import { contentPoint, type AgentStream } from './AgentStream';

type Agent = Pick<AgentStream, 'touch' | 'cancel'>;
interface Legacy {
  onInput?: () => void;
  video: { width: number; height: number };
  controller: Pick<ScrcpyControlMessageWriter, 'injectTouch'>;
}
interface Options {
  enabled: boolean;
  viewport: RefObject<HTMLDivElement | null>;
  keyboardInputRef: RefObject<HTMLInputElement | null>;
  agent: RefObject<Agent | undefined>;
  runtime: RefObject<Legacy | undefined>;
  onNavigate: (key: 'back' | 'home' | 'recent') => void;
}
interface Gesture {
  target: Agent | Legacy;
  canvas: HTMLCanvasElement;
  width: number;
  height: number;
  id: number;
  point: { x: number; y: number };
  timer?: number;
}
const WHEEL_ID = -1;
const clamp = (n: number, min = 0, max = 1) => Math.max(min, Math.min(n, max));

function frame(g: Gesture) {
  const box = g.canvas.getBoundingClientRect();
  const scale = Math.min(box.width / g.width, box.height / g.height);
  const width = g.width * scale, height = g.height * scale;
  return { width, height, left: box.left + (box.width - width) / 2, top: box.top + (box.height - height) / 2 };
}

function send(g: Gesture, phase: 'down' | 'move' | 'up' | 'cancel') {
  if ('touch' in g.target) {
    if (phase === 'cancel') return g.target.cancel();
    const box = frame(g);
    g.target.touch(phase, g.id, box.left + g.point.x * box.width, box.top + g.point.y * box.height);
    return;
  }
  const pressed = phase === 'down' || phase === 'move';
  g.target.onInput?.();
  void g.target.controller.injectTouch({
    action: { down: Action.Down, move: Action.Move, up: Action.Up, cancel: Action.Cancel }[phase],
    pointerId: ScrcpyPointerId.Finger,
    videoWidth: g.width, videoHeight: g.height,
    pointerX: Math.round(g.point.x * (g.width - 1)),
    pointerY: Math.round(g.point.y * (g.height - 1)),
    pressure: pressed ? 1 : 0, actionButton: Button.Primary, buttons: pressed ? Button.Primary : Button.None,
  }).catch(() => undefined);
}

export function useRemoteInput({ enabled, viewport, keyboardInputRef, agent, runtime, onNavigate }: Options) {
  const active = useRef<Gesture | undefined>(undefined);

  const cancel = useCallback(() => {
    const g = active.current;
    if (!g) return;
    active.current = undefined;
    window.clearInterval(g.timer);
    send(g, 'cancel');
  }, []);

  const start = useCallback((id: number, x: number, y: number): Gesture | undefined => {
    const canvas = viewport.current?.querySelector('canvas');
    const target = agent.current ?? runtime.current;
    if (!enabled || !canvas || !target) return;
    const { width, height } = 'video' in target ? target.video : canvas;
    if (!width || !height) return;
    const point = contentPoint(canvas.getBoundingClientRect(), width, height, x, y);
    if (point) return { target, canvas, width, height, id, point };
  }, [enabled, viewport, agent, runtime]);

  // Never finish an old touch on a newly connected phone or a rotated display.
  const move = useCallback((g: Gesture, end: boolean) => {
    if (g !== active.current) return;
    const size = 'video' in g.target ? g.target.video : g.canvas;
    if (g.target !== (agent.current ?? runtime.current) || !viewport.current?.contains(g.canvas)
      || size.width !== g.width || size.height !== g.height) return cancel();
    if (end) {
      active.current = undefined;
      window.clearInterval(g.timer);
    }
    send(g, end ? 'up' : 'move');
  }, [agent, runtime, viewport, cancel]);

  useEffect(() => {
    const node = viewport.current;
    if (!enabled || !node) return;
    function wheel(event: WheelEvent) {
      if (event.ctrlKey || event.metaKey || (!event.deltaX && !event.deltaY)) return;
      const g = start(WHEEL_ID, event.clientX, event.clientY);
      if (!g) return;
      event.preventDefault();
      if (active.current) return;
      const axis = Math.abs(event.deltaX) > Math.abs(event.deltaY) ? 'x' : 'y';
      const delta = axis === 'x' ? event.deltaX : event.deltaY;
      const extent = axis === 'x' ? frame(g).width : frame(g).height;
      const pixels = delta * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? extent : 1);
      const distance = clamp(Math.abs(pixels) / extent, 0.08, 0.35);
      // Keep both ends clear of Android system gestures near the screen edges.
      const center = clamp(g.point[axis], 0.06 + distance / 2, 0.94 - distance / 2);
      const from = center + Math.sign(delta) * distance / 2;
      g.point[axis] = from;
      active.current = g;
      send(g, 'down');
      let step = 0;
      g.timer = window.setInterval(() => {
        g.point[axis] = from - Math.sign(delta) * distance * (++step / 7);
        move(g, step === 7);
      }, 20);
    }
    const visibility = () => { if (document.hidden) cancel(); };
    node.addEventListener('wheel', wheel, { passive: false });
    window.addEventListener('blur', cancel);
    window.addEventListener('pagehide', cancel);
    document.addEventListener('visibilitychange', visibility);
    return () => {
      node.removeEventListener('wheel', wheel);
      window.removeEventListener('blur', cancel);
      window.removeEventListener('pagehide', cancel);
      document.removeEventListener('visibilitychange', visibility);
      cancel();
    };
  }, [enabled, viewport, start, move, cancel]);

  function onPointerDown(event: PointerEvent<HTMLDivElement>) {
    const g = start(event.pointerId, event.clientX, event.clientY);
    if (!g) return;
    event.preventDefault();
    if (active.current?.id === WHEEL_ID) cancel();
    if (active.current) return;
    if (event.pointerType === 'mouse') {
      keyboardInputRef.current?.focus({ preventScroll: true });
      if (event.button === 2) return onNavigate('back');
      if (event.button === 1) return onNavigate('home');
    }
    if (event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    active.current = g;
    send(g, 'down');
  }

  function onPointer(event: PointerEvent<HTMLDivElement>) {
    const g = active.current;
    if (!g || g.id !== event.pointerId) return;
    event.preventDefault();
    if (event.type === 'pointercancel' || event.type === 'lostpointercapture') return cancel();
    const box = frame(g);
    if (!box.width || !box.height) return cancel();
    g.point.x = clamp((event.clientX - box.left) / box.width);
    g.point.y = clamp((event.clientY - box.top) / box.height);
    move(g, event.type === 'pointerup');
  }

  function shortcut(event: KeyboardEvent<HTMLDivElement>): boolean {
    if (!enabled || !event.altKey || event.ctrlKey || event.metaKey || event.shiftKey
      || event.nativeEvent.isComposing || event.keyCode === 229) return false;
    const key = event.key.toLowerCase();
    if (key !== 'b' && key !== 'h' && key !== 'r') return false;
    event.preventDefault();
    if (!event.repeat) {
      cancel();
      onNavigate(key === 'b' ? 'back' : key === 'h' ? 'home' : 'recent');
    }
    return true;
  }

  return {
    cancel, shortcut,
    pointerProps: {
      onPointerDown, onPointerMove: onPointer, onPointerUp: onPointer,
      onPointerCancel: onPointer, onLostPointerCapture: onPointer,
      onContextMenu: (event: MouseEvent<HTMLDivElement>) => event.preventDefault(),
    },
  };
}

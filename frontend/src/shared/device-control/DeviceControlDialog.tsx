import { Button } from '@heroui/react';
import { AndroidKeyCode, AndroidKeyEventAction } from '@yume-chan/scrcpy';
import { useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import { useLoadingToast } from '../read-toast';
import { NoticeToast } from '../notice-toast';
import { keyboardInput, textChunks, type AgentKey } from './keyboard';
import { PHASE_LABEL, useControlSession, type DeviceControlTarget } from './useControlSession';
import { useRemoteInput } from './useRemoteInput';
import type { StreamMetrics } from './streamMetrics';
import type { DeviceControlSession } from './websocket-adb';
import './control.css';

export type { DeviceControlTarget } from './useControlSession';

interface Props {
  rootPath: string;
  open: boolean;
  target?: DeviceControlTarget;
  title?: string;
  /** Pre-issued session for tests or hosts that already obtained a token. */
  sessionOverride?: DeviceControlSession;
  onClose: () => void;
}


function ConnectionStatus({ meter, retry, streaming }: { meter: StreamMetrics; retry: () => void; streaming: boolean }) {
  const [data, setData] = useState<ReturnType<StreamMetrics['sample']>>();
  const [details, setDetails] = useState(false);
  const [fullScreen, setFullScreen] = useState(false);
  const [fullScreenError, setFullScreenError] = useState(false);
  useEffect(() => {
    const changed = () => setFullScreen(Boolean(document.fullscreenElement?.classList.contains('rc-dialog')));
    document.addEventListener('fullscreenchange', changed);
    return () => document.removeEventListener('fullscreenchange', changed);
  }, []);
  // biome-ignore lint/correctness/useExhaustiveDependencies: streaming 是出流开关键，切换时要清空上一段会话的采样并重启采样计时器。
  useEffect(() => {
    setData(undefined);
    const tick = setInterval(() => setData(meter.sample()), 1000);
    return () => clearInterval(tick);
  }, [meter, streaming]);
  const warning = streaming && data?.warning;
  return <div className="rc-network">
    <button type="button" aria-expanded={details} aria-label="连接详情" onClick={() => setDetails(!details)}
      className="rc-stats" title="查看下行速率、实际绘制帧率和 ERP 请求往返耗时">
      <span>↓ {streaming && data ? data.rate : '—'}</span>
      <span>{streaming && data ? data.fps : '—'} FPS</span>
      <span>ERP {data?.rtt == null ? '—' : data.rtt + ' ms'}</span>
      <span aria-hidden="true">{details ? '▴' : '▾'}</span>
    </button>
    {warning && !details && <div role="status" className="rc-warning">{warning}
      <Button size="sm" variant="secondary" onPress={retry}>重连</Button>
    </div>}
    {details && <section className="rc-details" aria-label="连接统计">
      <div className="rc-detail-actions">
        <Button size="sm" variant="secondary" onPress={() => setDetails(false)}>收起详情</Button>
        {document.fullscreenEnabled && <Button size="sm" variant="secondary" onPress={event => {
          const node = event.target.closest<HTMLElement>('.rc-dialog');
          if (!node) return;
          const change = fullScreen ? document.exitFullscreen() : node.requestFullscreen();
          void change.then(() => { setDetails(false); setFullScreenError(false); }).catch(() => setFullScreenError(true));
        }}>{fullScreen ? '退出全屏' : '全屏'}</Button>}
        {streaming && <Button size="sm" variant="secondary" onPress={() => { setDetails(false); retry(); }}>重新连接</Button>}
      </div>
      {fullScreenError && <p role="status">浏览器未允许全屏，可以继续在当前窗口操控。</p>}
      <dl>
        <dt>画面分辨率</dt><dd>{data?.display || '—'}</dd>
        <dt>首次出画</dt><dd>{data?.firstMs == null ? '—' : data.firstMs + ' ms'}</dd>
        <dt>操作后首帧</dt><dd>{data?.nextFrameMs == null ? '—' : data.nextFrameMs + ' ms'}</dd>
        <dt>上次画面更新</dt><dd>{!streaming || data?.age == null ? '—' : data.age + ' 秒前'}</dd>
        <dt>自动重连</dt><dd>{data?.retries ?? 0} 次</dd>
        <dt>视频通道</dt><dd>{data?.flowControl == null ? '—' : data.direct ? '局域网直连' : '网关中转'}</dd>
        <dt>视频流控</dt><dd>{data?.flowControl == null ? '—' : data.direct ? '直连传输' : data.flowControl ? '已启用' : '兼容模式'}</dd>
        <dt>画面额外延迟</dt><dd>{data?.extraDelayMs == null ? '—' : '最近帧 ' + data.extraDelayMs + ' ms'}</dd>
      </dl>
      <p>额外延迟以本段视频中最快的一帧为基准，无法反映端到端总耗时。静止时帧率和速率可降至零。</p>
      <p>操作后首帧只说明画面已更新。ERP 耗时取最近一次授权、续签或心跳。</p>
    </section>}
  </div>;
}

export default function DeviceControlDialog({ rootPath, open, target, title, sessionOverride, onClose }: Props) {
  const { agent, runtime, canvasHost, meter, phase, occupied, session, error, retry, key } =
    useControlSession(rootPath, open, target, sessionOverride);
  const [text, setText] = useState('');
  const [typing, setTyping] = useState(false);
  const viewport = useRef<HTMLDivElement | null>(null);
  const dialog = useRef<HTMLDivElement | null>(null);
  const surface = useRef<HTMLDivElement | null>(null);
  const manual = useRef<HTMLInputElement | null>(null);
  const keyboardInputRef = useRef<HTMLInputElement | null>(null);
  const inputQueue = useRef<Promise<void>>(Promise.resolve());
  const streaming = phase === 'streaming';
  const connecting = phase === 'idle' || phase === 'authorizing' || phase === 'connecting' || phase === 'reconnecting';
  useLoadingToast(open && connecting, PHASE_LABEL[phase]);
  const remote = useRemoteInput({ enabled: open && streaming, viewport, keyboardInputRef, agent, runtime, onNavigate: navigate });
  // biome-ignore lint/correctness/useExhaustiveDependencies: open 是对话框开关、key 是会话标识，两者变化时要清空已输入文字、收起文字面板并重置输入队列。
  useEffect(() => {
    setText('');
    setTyping(false);
    inputQueue.current = Promise.resolve();
  }, [open, key]);
  useEffect(() => {
    const node = dialog.current;
    const frame = surface.current;
    if (!open || !node || !frame) return;
    const previous = document.activeElement;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    node.focus({ preventScroll: true });
    // Chrome fixes the fullscreen element to the layout viewport. Only its
    // child can follow the area left visible above the Android keyboard.
    const screen = window.visualViewport;
    const size = () => {
      if (!screen?.height || !screen.width) return;
      frame.style.height = screen.height + 'px';
      frame.style.width = screen.width + 'px';
      frame.style.top = screen.offsetTop + 'px';
      frame.style.left = screen.offsetLeft + 'px';
    };
    size();
    screen?.addEventListener('resize', size);
    screen?.addEventListener('scroll', size);
    document.addEventListener('fullscreenchange', size);
    window.addEventListener('resize', size);
    return () => {
      screen?.removeEventListener('resize', size);
      screen?.removeEventListener('scroll', size);
      document.removeEventListener('fullscreenchange', size);
      window.removeEventListener('resize', size);
      document.body.style.overflow = overflow;
      if (previous instanceof HTMLElement) previous.focus({ preventScroll: true });
    };
  }, [open]);

  if (!open) return null;

  function navigate(action: 'back' | 'home' | 'recent') {
    if (!streaming) return;
    if (action === 'back') back();
    else press(action === 'home' ? AndroidKeyCode.AndroidHome : AndroidKeyCode.AndroidAppSwitch, action);
  }

  function queueInput(operation: () => void | Promise<void>) {
    inputQueue.current = inputQueue.current.then(operation).catch(() => undefined);
  }

  function press(keyCode: AndroidKeyCode, agentKey: AgentKey) {
    if (agent.current) { agent.current.key(agentKey); return; }
    const current = runtime.current;
    if (!current) return;
    queueInput(async () => {
      if (runtime.current !== current) return;
      meter.onInput();
      await current.controller.injectKeyCode({
        action: AndroidKeyEventAction.Down,
        keyCode,
        metaState: 0,
        repeat: 0,
      });
      if (runtime.current === current) await current.controller.injectKeyCode({
        action: AndroidKeyEventAction.Up,
        keyCode,
        metaState: 0,
        repeat: 0,
      });
    });
  }

  function back() {
    if (agent.current) { agent.current.key('back'); return; }
    const current = runtime.current;
    if (!current) return;
    queueInput(async () => {
      if (runtime.current !== current) return;
      meter.onInput();
      await current.controller.backOrScreenOn(AndroidKeyEventAction.Down);
      if (runtime.current === current) await current.controller.backOrScreenOn(AndroidKeyEventAction.Up);
    });
  }

  function insertText(value: string): boolean {
    if (!value || phase !== 'streaming') return false;
    if (agent.current) {
      return agent.current.text(value);
    }
    const current = runtime.current;
    if (!current) return false;
    meter.onInput();
    for (const chunk of textChunks(value)) {
      queueInput(() => runtime.current === current ? current.controller.injectText(chunk) : undefined);
    }
    return true;
  }

  function sendText() {
    const value = text;
    if (insertText(value)) setText('');
  }

  function onKeyboard(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (phase !== 'streaming') return;
    if (remote.shortcut(event)) return;
    const input = keyboardInput(event.nativeEvent);
    if (!input) return;
    event.preventDefault();
    if (input.type === 'text') insertText(input.text);
    else press(input.code, input.key);
  }


  const content = <>
    <header className="rc-header">
      <div className="rc-title">
        <h2>{title ?? '远程操控设备'}</h2>
        <span className="rc-phase" data-phase={phase}>{PHASE_LABEL[phase]}</span>
        {session && <small>{session.deviceSerial} · {session.mode === 'hold' ? '人工处理' : '空闲设备'}</small>}
      </div>
      <ConnectionStatus meter={meter} streaming={streaming} retry={() => retry()} />
      <Button size="sm" variant="secondary" className="rc-close" onPress={onClose}>关闭</Button>
    </header>
    <NoticeToast source="device-automation-busy" title={session?.automationBusy ? '设备上的自动任务可能仍在执行，人工操作可能与其冲突。' : ''} tone="warning" timeout={0} />
    <main className="rc-body">
      <div ref={viewport} {...remote.pointerProps} role="application" aria-label="远程设备画面" className="rc-view" onKeyDown={onKeyboard}
        onCompositionEnd={(event) => {
          insertText(event.data);
          if (keyboardInputRef.current) keyboardInputRef.current.value = '';
        }}
        onPaste={(event) => {
          event.preventDefault();
          insertText(event.clipboardData.getData('text'));
        }}>
        <div ref={canvasHost} className="rc-canvas" />
        <input ref={keyboardInputRef} className="pointer-events-none absolute inset-0 h-full w-full opacity-0"
          aria-label="手机键盘输入" inputMode="none" tabIndex={-1} autoComplete="off" spellCheck={false} readOnly={!streaming} />
        {(connecting || phase === 'syncing') && <div className="rc-message" role="status">{PHASE_LABEL[phase]}</div>}
        {phase === 'error' && <div role="alert" className="rc-message">
          <p>{error}</p><Button variant="secondary" onPress={() => retry()}>重新连接</Button>
        </div>}
        {phase === 'occupied' && occupied && <div role="alert" className="rc-message">
          <p>{occupied.code === 'DEVICE_CONTROL_OCCUPIED' ? '设备正在被另一个会话操控' : '设备正在执行自动任务'}</p>
          <p>{occupied.code === 'DEVICE_CONTROL_OCCUPIED'
            ? '强行抢占会关闭对方当前的连接。'
            : '强行抢占可能与当前自动任务冲突，导致任务失败或结果未知。'}</p>
          <div className="flex gap-2">
            <Button size="sm" variant="secondary" onPress={onClose}>取消</Button>
            <Button size="sm" variant="danger" onPress={() => retry(true)}>强行抢占</Button>
          </div>
        </div>}
      </div>
      <div className="rc-controls">
        <nav aria-label="安卓导航">
          <Button variant="secondary" isDisabled={!streaming} onPress={() => navigate('back')}>返回</Button>
          <Button variant="secondary" isDisabled={!streaming} onPress={() => navigate('home')}>主页</Button>
          <Button variant="secondary" isDisabled={!streaming} onPress={() => navigate('recent')}>最近任务</Button>
          <Button variant="secondary" isDisabled={!streaming} onPress={() => press(AndroidKeyCode.Enter, 'enter')}>回车</Button>
          <Button variant="secondary" className="rc-toggle" aria-expanded={typing} onPress={() => {
            setTyping(!typing);
            if (!typing) requestAnimationFrame(() => manual.current?.focus());
          }}>{typing ? '收起' : '文字'}</Button>
        </nav>
        <div className="rc-compose" data-open={typing}>
          <input ref={manual} value={text} onChange={(event) => setText(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.nativeEvent.isComposing && event.nativeEvent.keyCode !== 229) {
                event.preventDefault();
                sendText();
              }
            }}
            placeholder="输入文字到手机" aria-label="发送文字到手机" maxLength={500} />
          <Button size="sm" variant="secondary" isDisabled={!streaming || !text} onPress={sendText}>发送文字</Button>
          {session?.transport === 'agent-stream-v1' &&
            <small>中英文文本可能写入手机剪贴板，请勿发送密码。</small>}
        </div>
        <div className="rc-help">
          <p>点击画面后可以直接输入。英文被转成汉字时，请切换手机输入法或使用发送文字。</p>
          <p>滚轮滑动，右键返回，中键回主页。</p>
          <p>Alt+B 返回　Alt+H 主页　Alt+R 最近任务</p>
        </div>
        <Button variant="secondary" className="rc-retry" isDisabled={!streaming} onPress={() => retry()}>重连</Button>
      </div>
    </main>
  </>;

  return createPortal(<div ref={dialog} className="rc-dialog" tabIndex={-1}
    role="dialog" aria-modal="true" aria-label={title ?? '远程操控设备'}>
    <div ref={surface} className="rc-surface">{content}</div>
  </div>, document.body);
}

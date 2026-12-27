import { expect, it } from 'vitest';
import { StreamMetrics } from './streamMetrics';

it('以真实经过时间折算码率与渲染率，静屏不标断线', () => {
  let now = 0;
  const meter = new StreamMetrics(() => now);
  meter.onBytes(250_000);
  meter.onFrame();
  meter.onFrame();
  now = 2000;
  expect(meter.sample()).toMatchObject({ fps: 1, rate: '1.00 Mbps', warning: '', firstMs: 0 });
  now = 32000;
  expect(meter.sample()).toMatchObject({ fps: 0, rate: '0 kbps', age: 32, warning: '' });
});

it('操作后未收到画面才提示，后续操作不能无限延长等待', () => {
  let now = 0;
  const meter = new StreamMetrics(() => now);
  meter.onFrame();
  now = 10;
  meter.onInput();
  now = 2500;
  meter.onInput();
  expect(meter.sample().warning).toContain('未更新');
  now += 100;
  meter.onFrame();
  expect(meter.sample()).toMatchObject({ warning: '', nextFrameMs: 2590 });
  meter.heartbeatFailed = true;
  expect(meter.sample().warning).toContain('心跳');
  meter.ack(85.4);
  expect(meter.sample()).toMatchObject({ warning: '', rtt: 85 });
});

it('重连后清空旧画面和未响应提示，保留首次出画耗时和重连次数', () => {
  let now = 100;
  const meter = new StreamMetrics(() => now);
  now = 1240;
  meter.onFrame();
  meter.onInput();
  meter.onBytes(1000);
  meter.onDisplay(100, 200);
  meter.reconnect();
  now = 5000;
  expect(meter.sample()).toMatchObject({ rate: '0 kbps', fps: 0, firstMs: 1140, retries: 1, warning: '', display: '' });
});
it('静屏保留最近帧额外延迟，换屏和重连清除旧采样', () => {
  let now = 0;
  const meter = new StreamMetrics(() => now);
  meter.onDisplay(400, 800, true);
  meter.onFrame(48.6);
  now = 16000;
  expect(meter.sample()).toMatchObject({ extraDelayMs: 49, flowControl: true, age: 16 });
  meter.onDisplay(800, 400);
  expect(meter.sample()).toMatchObject({ extraDelayMs: undefined, flowControl: false, age: undefined });
  meter.onFrame(0);
  expect(meter.sample().extraDelayMs).toBe(0);
  meter.reconnect();
  expect(meter.sample()).toMatchObject({ extraDelayMs: undefined, flowControl: undefined });
});

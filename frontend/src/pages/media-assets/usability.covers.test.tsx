import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, expect, it, vi } from 'vitest';
import AssetPreview from './AssetPreview';
import { CursorTail } from './CursorFeed';
import type { Asset } from './contracts';

const video: Asset = {
  assetId: '1', kind: 'video', filename: 'TEST_video.mp4', contentType: 'video/mp4', sizeBytes: 16,
  description: null, tags: [], status: 'ready', failureReason: null, uploadedAt: null,
  uploadedByPrefix: null, createdAt: '2026-01-16T00:00:00Z', url: 'https://media.test/TEST_video.mp4',
  urlExpiresAt: null, captionUrl: null, captionLanguage: null,
};

afterEach(() => {
  toastQueue.clear();
});

it('shows the server cover for a compact video instead of decoding a frame', () => {
  const getContext = vi.fn(() => { throw new Error('封面已提供，不应抽帧'); });
  Object.defineProperty(HTMLCanvasElement.prototype, 'getContext', { configurable: true, value: getContext });
  render(<AssetPreview asset={{ ...video, coverUrl: 'https://media.test/TEST_cover.jpg', width: 1080, height: 1920 }}
    root="" compact />);
  const cover = screen.getByRole('img', { name: '视频封面 TEST_video.mp4' });
  expect(cover).toHaveAttribute('src', 'https://media.test/TEST_cover.jpg');
  expect(cover).toHaveAttribute('loading', 'lazy');
  expect(screen.queryByLabelText('视频预览 TEST_video.mp4')).toBeNull();
  expect(getContext).not.toHaveBeenCalled();
  const box = cover.closest('.media-preview') as HTMLElement;
  expect(String(box.style.aspectRatio).replace(/\s+/g, '')).toBe('1080/1920');
});

it('falls back from a failed cover to the video element and then to the unavailable notice', () => {
  render(<><AssetPreview asset={{ ...video, coverUrl: 'https://media.test/TEST_cover.jpg' }} root="" compact />
    <Toast.Provider /></>);
  fireEvent.error(screen.getByRole('img', { name: '视频封面 TEST_video.mp4' }));
  const fallback = screen.getByLabelText('视频预览 TEST_video.mp4');
  expect(fallback).toHaveAttribute('src', video.url);
  fireEvent.error(fallback);
  expect(screen.getByText('暂时无法预览此文件。')).toBeVisible();
  expect(screen.getByRole('button', { name: '重新获取预览' })).toBeVisible();
  expect(screen.queryByRole('img', { name: '视频封面 TEST_video.mp4' })).toBeNull();
});

it('captures the fallback frame at the video ratio with a 720px long edge', () => {
  const context = { drawImage: vi.fn(), fillRect: vi.fn() };
  Object.defineProperty(HTMLCanvasElement.prototype, 'getContext', { configurable: true, value: vi.fn(() => context) });
  Object.defineProperty(HTMLCanvasElement.prototype, 'toDataURL',
    { configurable: true, value: vi.fn(() => 'data:image/jpeg;base64,TEST_portrait') });
  Object.defineProperty(HTMLVideoElement.prototype, 'videoWidth', { configurable: true, value: 1080 });
  Object.defineProperty(HTMLVideoElement.prototype, 'videoHeight', { configurable: true, value: 1920 });
  Object.defineProperty(HTMLVideoElement.prototype, 'duration', { configurable: true, value: 4 });
  Object.defineProperty(HTMLVideoElement.prototype, 'currentTime', { configurable: true, writable: true, value: 0 });
  const callbacks: FrameRequestCallback[] = [];
  vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback) => {
    callbacks.push(callback);
    return callbacks.length;
  });
  render(<AssetPreview asset={video} root="" compact />);
  const preview = screen.getByLabelText('视频预览 TEST_video.mp4');
  fireEvent.loadedData(preview);
  expect(preview).toHaveProperty('currentTime', 0.05);
  fireEvent.seeked(preview);
  act(() => callbacks.forEach((callback) => callback(0)));
  expect(context.drawImage).toHaveBeenCalledWith(preview, 0, 0, 405, 720);
  expect(screen.getByRole('img', { name: '视频封面 TEST_video.mp4' }))
    .toHaveAttribute('src', 'data:image/jpeg;base64,TEST_portrait');
});

it('keeps a failed page visible after the last cursor is reached', async () => {
  const user = userEvent.setup({ delay: null });
  const retry = vi.fn();
  render(<><CursorTail hasMore={false} extending={false} error="你没有权限查看此内容。" loadMore={vi.fn()} retry={retry} />
    <Toast.Provider /></>);
  expect(await screen.findByText('加载更多失败')).toBeVisible();
  expect(screen.getByText('你没有权限查看此内容。')).toBeVisible();
  expect(screen.queryByRole('button', { name: '加载更多' })).toBeNull();
  await user.click(screen.getByRole('button', { name: '重试加载' }));
  expect(retry).toHaveBeenCalledTimes(1);
});

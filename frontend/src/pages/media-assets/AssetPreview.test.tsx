import { act, fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import AssetPreview from './AssetPreview';
import type { Asset } from './contracts';

const video: Asset = {
  assetId: '1', kind: 'video', filename: 'TEST_video.mp4', contentType: 'video/mp4', sizeBytes: 16,
  description: null, tags: [], status: 'ready', failureReason: null, uploadedAt: null,
  uploadedByPrefix: null, createdAt: '2026-01-01T00:00:00Z', url: 'https://media.test/TEST_video.mp4',
  urlExpiresAt: null, usedBy: null, usageCount: null, captionUrl: null, captionLanguage: null,
};

it('defers compact video downloads and keeps the detail preview eager', () => {
  const { rerender } = render(<AssetPreview asset={video} root="" compact />);
  const compact = screen.getByLabelText('视频预览 TEST_video.mp4');
  expect(compact).toHaveAttribute('loading', 'lazy');
  expect(compact).toHaveAttribute('preload', 'metadata');
  expect(compact).toHaveAttribute('width', '640');
  expect(compact).toHaveAttribute('height', '360');
  expect(compact).toHaveAttribute('crossorigin', 'anonymous');
  expect(screen.queryByText('未提供字幕')).toBeNull();

  rerender(<AssetPreview asset={video} root="" />);
  const detail = screen.getByLabelText('视频预览 TEST_video.mp4');
  expect(detail).not.toHaveAttribute('loading');
  expect(detail).toHaveAttribute('preload', 'metadata');
  expect(detail).toHaveAttribute('width', '1280');
  expect(detail).toHaveAttribute('height', '720');
});

it('captures a compact poster only after a decoded frame is presented', () => {
  const context = { drawImage: vi.fn(), fillRect: vi.fn() };
  const getContext = vi.fn(() => context);
  const toDataURL = vi.fn(() => 'data:image/jpeg;base64,TEST_poster');
  const callbacks: FrameRequestCallback[] = [];
  vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback) => {
    callbacks.push(callback);
    return callbacks.length;
  });
  Object.defineProperty(HTMLCanvasElement.prototype, 'getContext', { configurable: true, value: getContext });
  Object.defineProperty(HTMLCanvasElement.prototype, 'toDataURL', { configurable: true, value: toDataURL });
  Object.defineProperty(HTMLVideoElement.prototype, 'videoWidth', { configurable: true, value: 1280 });
  Object.defineProperty(HTMLVideoElement.prototype, 'videoHeight', { configurable: true, value: 720 });
  Object.defineProperty(HTMLVideoElement.prototype, 'duration', { configurable: true, value: 6 });
  Object.defineProperty(HTMLVideoElement.prototype, 'currentTime', { configurable: true, writable: true, value: 0 });
  render(<AssetPreview asset={video} root="" compact />);
  const preview = screen.getByLabelText('视频预览 TEST_video.mp4');
  fireEvent.loadedData(preview);

  expect(preview).toHaveProperty('currentTime', 0.05);
  expect(context.drawImage).not.toHaveBeenCalled();
  fireEvent.seeked(preview);
  expect(context.drawImage).not.toHaveBeenCalled();
  act(() => callbacks.forEach((callback) => callback(0)));

  expect(context.drawImage).toHaveBeenCalled();
  expect(screen.getByRole('img', { name: '视频封面 TEST_video.mp4' })).toHaveAttribute('src', 'data:image/jpeg;base64,TEST_poster');
  expect(screen.queryByLabelText('视频预览 TEST_video.mp4')).toBeNull();
  expect(screen.queryByText('未提供字幕')).toBeNull();
});

it('renders a server-provided WebVTT caption track', () => {
  render(<AssetPreview asset={{ ...video, captionUrl: 'https://media.test/caption.vtt', captionLanguage: 'zh-CN' }} root="" />);
  const track = document.querySelector('track');
  expect(track).toHaveAttribute('kind', 'captions');
  expect(track).toHaveAttribute('src', 'https://media.test/caption.vtt');
  expect(track).toHaveAttribute('srclang', 'zh-CN');
  expect(screen.queryByText('未提供字幕')).toBeNull();
});

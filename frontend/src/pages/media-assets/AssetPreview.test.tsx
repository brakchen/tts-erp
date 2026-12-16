import { render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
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
  expect(compact).toHaveAttribute('preload', 'none');
  expect(compact).toHaveAttribute('width', '640');
  expect(compact).toHaveAttribute('height', '360');
  expect(screen.getByText('未提供字幕')).toBeVisible();

  rerender(<AssetPreview asset={video} root="" />);
  const detail = screen.getByLabelText('视频预览 TEST_video.mp4');
  expect(detail).not.toHaveAttribute('loading');
  expect(detail).toHaveAttribute('preload', 'metadata');
  expect(detail).toHaveAttribute('width', '1280');
  expect(detail).toHaveAttribute('height', '720');
});

it('renders a server-provided WebVTT caption track', () => {
  render(<AssetPreview asset={{ ...video, captionUrl: 'https://media.test/caption.vtt', captionLanguage: 'zh-CN' }} root="" />);
  const track = document.querySelector('track');
  expect(track).toHaveAttribute('kind', 'captions');
  expect(track).toHaveAttribute('src', 'https://media.test/caption.vtt');
  expect(track).toHaveAttribute('srclang', 'zh-CN');
  expect(screen.queryByText('未提供字幕')).toBeNull();
});

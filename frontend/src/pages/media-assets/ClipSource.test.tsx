import { render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import ClipSource from './ClipSource';
import type { Asset } from './contracts';

const asset: Asset = {
  assetId: '1', kind: 'video', filename: '模板7_分镜2.mp4', contentType: 'video/mp4', sizeBytes: 1,
  description: null, tags: [], status: 'ready', failureReason: null, uploadedAt: null,
  uploadedByPrefix: null, createdAt: '2026-12-30T00:00:00Z', url: null, urlExpiresAt: null,
  captionUrl: null, captionLanguage: null, usedBy: null,
  usedByPacks: [
    { packId: '8', name: '长袖视频模板 / 模板8', position: 2 },
    { packId: '9', name: '长袖视频模板 / 模板9', position: 2 },
  ],
  usageCount: 0,
};

it('shows the filename and every source pack position', () => {
  render(<ClipSource asset={asset} />);
  expect(screen.getByText('模板7_分镜2.mp4')).toBeVisible();
  expect(screen.getByText('长袖视频模板 / 模板8 · 第 2 段；长袖视频模板 / 模板9 · 第 2 段')).toBeVisible();
});

import { render } from '@testing-library/react';
import axe from 'axe-core';
import { afterEach, expect, it, vi } from 'vitest';
import AppShell from '../app/AppShell';
import SeriesDataTable from '../pages/bi-cockpit/SeriesDataTable';
import AssetPreview from '../pages/media-assets/AssetPreview';
import type { Asset } from '../pages/media-assets/contracts';
import type { CockpitSeriesPoint } from '../pages/bi-cockpit/contracts';

const bootstrap = {
  rootPath: '/tts', pageId: 'dashboard', releaseId: 'TEST',
  navigation: [{ id: 'dashboard', label: '控制台', group: '总览', href: '/tts/v2/pages/dashboard' }],
};

const row: CockpitSeriesPoint = {
  date: '2026-01-01', gmv: '100', order_count: 1, ad_spend: '8', net_profit: '30', forecast_profit: '31',
  roi_real: '3.75', roi_breakeven: '4.2', ad_system_actual_roi: '2.1', ad_system_breakeven_roi: '1.95',
};

const video: Asset = {
  assetId: '1', kind: 'video', filename: 'TEST_video.mp4', contentType: 'video/mp4', sizeBytes: 16,
  description: null, tags: [], status: 'ready', failureReason: null, uploadedAt: null,
  uploadedByPrefix: null, createdAt: '2026-01-01T00:00:00Z', url: 'https://media.test/video.mp4',
  urlExpiresAt: null, usedBy: null, usageCount: null,
  captionUrl: 'https://media.test/video.vtt', captionLanguage: 'zh-CN',
};

async function violations(container: HTMLElement) {
  const result = await axe.run(container, { rules: { 'color-contrast': { enabled: false } } });
  return result.violations.map((item) => ({ id: item.id, nodes: item.nodes.map((node) => node.target) }));
}

afterEach(() => { vi.unstubAllGlobals(); });

it('passes axe checks for the shared shell, chart alternative and captioned media', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ sources: [] }))));
  const shell = render(<AppShell bootstrap={bootstrap} title="控制台"><p>TEST_content</p></AppShell>);
  expect(await violations(shell.container)).toEqual([]);
  shell.unmount();

  const chart = render(<SeriesDataTable id="TEST_chart" kind="trend" rows={[row]} />);
  expect(await violations(chart.container)).toEqual([]);
  chart.unmount();

  const media = render(<AssetPreview asset={video} root="" />);
  expect(await violations(media.container)).toEqual([]);
});

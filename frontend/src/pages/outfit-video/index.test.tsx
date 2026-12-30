import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import OutfitVideo from './index';

const bootstrap: PageProps['bootstrap'] = {
  rootPath: '/tts', pageId: 'runninghub', releaseId: 'TEST', navigation: [],
  roleCapabilities: { readwrite: true, admin: true },
};
const names = ['薄荷绿衬衫', '白色连衣裙', '黑色西装', '印花T恤', '米色针织开衫', '浅蓝牛仔外套', '印花半裙', '卡其风衣', '灰色连帽卫衣', '真丝衬衫', '运动套装', '针织连衣裙'];
const ids = ['mint', 'dress', 'suit', 'tee', 'cardigan', 'denim', 'skirt', 'trench', 'hoodie', 'silk', 'sport', 'knit-dress'];
const assets = names.map((filename, index) => ({
  asset_id: index + 1,
  kind: 'image',
  filename,
  content_type: 'image/png',
  size_bytes: 100,
  description: null,
  tags: [],
  status: 'ready',
  failure_reason: null,
  uploaded_at: null,
  uploaded_by_prefix: null,
  created_at: '2026-12-30T00:00:00Z',
  url: null,
  url_expires_at: null,
  captionUrl: null,
  captionLanguage: null,
}));
const json = (data: unknown) => new Response(JSON.stringify(data), { status: 200 });

function mockFetch() {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.includes('/v2/media/assets')) {
      return json({ items: assets, total: 12, limit: 12, offset: 0, nextCursor: null });
    }
    if (url.includes('/v2/video-generation/downloads')) {
      return json({
        items: [{
          id: 'delivery-1', name: 'final.mp4', kind: 'original', sizeBytes: 10,
          sha256: 'a'.repeat(64), downloadEligible: true,
          webViewLink: 'https://drive.google.com/file/d/TEST/view', driveFileId: 'TEST_drive',
        }],
        total: 1, limit: 40, offset: 0,
      });
    }
    if (url.includes('/v2/video-generation/batches')) return json({ items: [], total: 0, limit: 30, offset: 0 });
    if (url.includes('/v2/video-qc/dashboard')) return json({ jobs: [], nodes: [], counts: {}, states: {}, quality: {}, total: 0 });
    if (url.includes('/v2/video-generation/providers')) return json({ items: [] });
    if (url.includes('/v2/video-generation/workflows')) return json({ items: [] });
    return json({ items: [] });
  }));
}

function renderPage() {
  return render(<><OutfitVideo bootstrap={bootstrap} /><Toast.Provider /></>);
}

function mockRects() {
  const positions = new Map(ids.map((id, index) => [id, { x: index % 6 * 100, y: Math.floor(index / 6) * 100 }]));
  for (const id of ids) {
    const element = document.querySelector(`[data-image="${id}"]`) as HTMLElement;
    const point = positions.get(id)!;
    element.getBoundingClientRect = () => ({
      x: point.x, y: point.y, left: point.x, top: point.y,
      right: point.x + 90, bottom: point.y + 90, width: 90, height: 90,
      toJSON: () => ({}),
    }) as DOMRect;
  }
  const grid = document.querySelector('#image-grid') as HTMLElement;
  grid.getBoundingClientRect = () => ({ x: 0, y: 0, left: 0, top: 0, right: 600, bottom: 200, width: 600, height: 200, toJSON: () => ({}) }) as DOMRect;
  grid.setPointerCapture = vi.fn();
  grid.releasePointerCapture = vi.fn();
  grid.hasPointerCapture = vi.fn(() => true);
  return { grid, positions };
}

afterEach(() => {
  toastQueue.clear();
  history.replaceState(null, '', '/');
});

it('supports additive mouse drag selection without a phantom click', async () => {
  const user = userEvent.setup({ delay: null });
  mockFetch();
  renderPage();
  const suit = await screen.findByLabelText('选择 黑色西装');
  const sport = screen.getByLabelText('选择 运动套装');
  const { grid, positions } = mockRects();
  const start = positions.get('suit')!;
  const end = positions.get('sport')!;

  fireEvent.pointerDown(suit, { pointerId: 1, pointerType: 'mouse', button: 0, clientX: start.x + 45, clientY: start.y + 45 });
  fireEvent.pointerMove(grid, { pointerId: 1, pointerType: 'mouse', clientX: end.x + 45, clientY: end.y + 45 });
  fireEvent.pointerUp(grid, { pointerId: 1, pointerType: 'mouse', clientX: end.x + 45, clientY: end.y + 45 });

  expect(screen.getAllByRole('checkbox', { checked: true })).toHaveLength(8);
  await user.click(suit);
  expect(screen.getAllByRole('checkbox', { checked: true })).toHaveLength(7);
});

it('shows Drive eligibility only from the server without manual review actions', async () => {
  mockFetch();
  history.replaceState(null, '', '#downloads');
  renderPage();

  expect(await screen.findByText('Google Drive · 共享云端硬盘')).toBeVisible();
  expect(screen.getByText('final.mp4')).toBeVisible();
  expect(screen.getByRole('link', { name: '下载' })).toHaveAttribute('href', '/tts/v2/video-generation/downloads/delivery-1/content');
  expect(screen.queryByText('人工通过')).not.toBeInTheDocument();
});

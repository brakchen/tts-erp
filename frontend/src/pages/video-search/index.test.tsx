import { Toast, toastQueue } from '@heroui/react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import VideoSearch from './index';

const props: PageProps = { bootstrap: { rootPath: '/tts', pageId: 'video-search', navigation: [], releaseId: 'TEST' } };
const writeProps: PageProps = { bootstrap: { ...props.bootstrap, roleCapabilities: { readwrite: true, admin: false } } };
const items = Array.from({ length: 100 }, (_, rank) => ({
  rank: rank + 1,
  awemeId: String(100000 + rank),
  videoPk: 500 + rank,
  similarity: 0.99 - rank * 0.001,
  confirmedAllowed: rank < 20,
  replacedByFeedback: false,
}));
const initial = {
  datasetId: 'sq_v1', author: 'TEST 博主', throughPk: 599, totalWorks: 240,
  distinctFiles: 220, candidateCount: 219, nearThreshold: null, rankerVersion: '1.0.0',
  ranking: 'frozen', confirmedCount: 0, driveIndexUrl: 'https://drive.google.com/drive/folders/TEST', items,
};
const dynamic = {
  ...initial, confirmedCount: 2,
  items: items.map((item) => item.rank === 42 ? { ...item, replacedByFeedback: true } : item),
};
const uploadResult = {
  datasetId: 'sq_v1', mediaKind: 'video', throughPk: 340650, totalWorks: 340651,
  distinctFiles: 335822, candidateCount: 335822, driveIndexUrl: initial.driveIndexUrl,
  items: items.slice(0, 3).map((item, index) => ({ ...item, author: `TEST 博主 ${index}`, confirmedAllowed: false })),
};
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });

afterEach(() => { toastQueue.clear(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe('video search workflow', () => {
  it('searches, applies confirmations, switches rankings and copies IDs', async () => {
    const user = userEvent.setup({ delay: null });
    const calls: [string, RequestInit][] = [];
    vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
      calls.push([path, init]);
      if (path.endsWith('/rank')) return json(dynamic);
      return json(initial);
    }));
    const writeText = vi.fn(async () => {});
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    render(<><VideoSearch {...props} /><Toast.Provider /></>);
    await user.type(screen.getByLabelText('作品号'), '7627984850598792475');
    await user.click(screen.getByRole('button', { name: '开始检索' }));
    expect(await screen.findByText('TEST 博主')).toBeVisible();
    expect(screen.getByText('快照行 599')).toBeVisible();
    expect(screen.getAllByRole('checkbox', { name: /确认作品/ })).toHaveLength(20);
    await user.click(screen.getByRole('button', { name: '全选首屏' }));
    await user.click(screen.getByRole('button', { name: '清空确认' }));
    await user.click(screen.getByRole('checkbox', { name: '确认作品 100000' }));
    await user.click(screen.getByRole('checkbox', { name: '确认作品 100001' }));
    await user.click(screen.getByRole('button', { name: '应用确认并生成 100 条' }));
    expect(await screen.findAllByText('反馈补入')).not.toHaveLength(0);
    const body = JSON.parse(String(calls.at(-1)?.[1].body));
    expect(body).toMatchObject({ awemeId: '7627984850598792475', throughPk: 599, near: false,
      confirmed: ['100000', '100001'] });
    await user.click(screen.getByRole('button', { name: '原排序' }));
    expect(screen.queryByText('反馈补入')).toBeNull();
    await user.click(screen.getByRole('button', { name: '冻结版 1.0.0' }));
    expect(await screen.findByText('反馈补入')).toBeVisible();
    await user.click(screen.getByRole('button', { name: '复制作品号 100000' }));
    expect(writeText).toHaveBeenCalledWith('100000');
    expect(screen.getByRole('link', { name: '打开原片索引' })).toHaveAttribute('href', initial.driveIndexUrl);
    expect(calls[0][0]).toContain('/v2/video-search/seed?awemeId=7627984850598792475&near=false');
  });

  it('uploads a video with local preview and searches the whole library', async () => {
    const user = userEvent.setup({ delay: null });
    const calls: [string, RequestInit][] = [];
    vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
      calls.push([path, init]);
      return json(uploadResult);
    }));
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: vi.fn(() => 'blob:TEST-video') });
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() });
    render(<><VideoSearch {...props} /><Toast.Provider /></>);
    expect(screen.getByRole('button', { name: '上传并检索' })).toBeVisible();
    const file = new File(['TEST video'], 'query.mp4', { type: 'video/mp4' });
    await user.upload(screen.getByLabelText('视频或图片'), file);
    expect(screen.getByLabelText('本地视频预览 query.mp4')).toHaveAttribute('src', 'blob:TEST-video');
    expect(await screen.findByText('全库视频')).toBeVisible();
    expect(screen.getByRole('button', { name: '更换文件' })).toBeVisible();
    expect(screen.getByText('TEST 博主 0')).toBeVisible();
    const thumbnail = screen.getByRole('img', { name: '视频预览 100000' });
    expect(thumbnail).toHaveAttribute('src', '/tts/v2/video-search/thumbnail?awemeId=100000');
    fireEvent.error(thumbnail);
    expect(screen.getByText('预览加载失败')).toBeVisible();
    expect(screen.queryByRole('img', { name: '视频预览 100000' })).toBeNull();
    expect(screen.queryAllByRole('checkbox', { name: /确认作品/ })).toHaveLength(0);
    expect(calls).toHaveLength(1);
    expect(calls[0][0]).toContain('/v2/video-search/upload?datasetId=sq_v1');
    expect(calls[0][1].method).toBe('POST');
    expect(calls[0][1].body).toBeInstanceOf(FormData);
    expect((calls[0][1].body as FormData).get('file')).toBe(file);
    const replacement = new File(['TEST replacement'], 'replacement.mp4', { type: 'video/mp4' });
    await user.upload(screen.getByLabelText('视频或图片'), replacement);
    await waitFor(() => expect(calls).toHaveLength(2));
    expect((calls[1][1].body as FormData).get('file')).toBe(replacement);
  });

  it('creates a Drive share link for one result on demand', async () => {
    const user = userEvent.setup({ delay: null });
    const calls: [string, RequestInit][] = [];
    vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
      calls.push([path, init]);
      if (path.endsWith('/drive-link')) return json({
        awemeId: '100000', driveUrl: 'https://drive.google.com/file/d/TEST_file/view', permissionCreated: true,
      });
      return json(uploadResult);
    }));
    render(<><VideoSearch {...writeProps} /><Toast.Provider /></>);
    await user.upload(screen.getByLabelText('视频或图片'), new File(['TEST video'], 'query.mp4', { type: 'video/mp4' }));
    expect(await screen.findByText('全库视频')).toBeVisible();
    await user.click(screen.getByRole('button', { name: '创建公开链接 100000' }));
    expect(await screen.findByRole('link', { name: '打开分享链接' }))
      .toHaveAttribute('href', 'https://drive.google.com/file/d/TEST_file/view');
    const call = calls.find(([path]) => path.endsWith('/drive-link'));
    expect(call?.[1].method).toBe('POST');
    expect(JSON.parse(String(call?.[1].body))).toEqual({ awemeId: '100000' });
  });

  it('previews and uploads an image through the same search workflow', async () => {
    const user = userEvent.setup({ delay: null });
    vi.stubGlobal('fetch', vi.fn(async () => json({ ...uploadResult, mediaKind: 'image' })));
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: vi.fn(() => 'blob:TEST-image') });
    render(<><VideoSearch {...props} /><Toast.Provider /></>);
    await user.upload(screen.getByLabelText('视频或图片'), new File(['TEST image'], 'query.png', { type: 'image/png' }));
    expect(screen.getByAltText('本地图片预览 query.png')).toHaveAttribute('src', 'blob:TEST-image');
    expect(await screen.findByText('全库视频')).toBeVisible();
  });

  it('rejects an unsupported local file without calling the API', async () => {
    const fetcher = vi.fn(async () => json(uploadResult));
    vi.stubGlobal('fetch', fetcher);
    render(<><VideoSearch {...props} /><Toast.Provider /></>);
    fireEvent.change(screen.getByLabelText('视频或图片'), { target: { files: [new File(['TEXT'], 'query.txt', { type: 'text/plain' })] } });
    expect(await screen.findByText('请选择 JPEG、PNG、WebP、MP4、WebM 或 MOV 文件')).toBeVisible();
    expect(screen.getByRole('button', { name: '上传并检索' })).toBeVisible();
    expect(fetcher).not.toHaveBeenCalled();
  });

  it('clears an in-flight aweme loading state when upload starts', async () => {
    const user = userEvent.setup({ delay: null });
    vi.stubGlobal('fetch', vi.fn(async (path: string) => {
      if (path.includes('/seed?')) return new Promise<Response>(() => {});
      return json(uploadResult);
    }));
    render(<><VideoSearch {...props} /><Toast.Provider /></>);
    await user.type(screen.getByLabelText('作品号'), '123');
    await user.click(screen.getByRole('button', { name: '开始检索' }));
    await user.upload(screen.getByLabelText('视频或图片'), new File(['TEST video'], 'query.mp4', { type: 'video/mp4' }));
    expect(await screen.findByText('全库视频')).toBeVisible();
    await waitFor(() => expect(screen.queryByText('正在检索视频')).toBeNull());
  });

  it('keeps failures out of the empty state and supports retry', async () => {
    const user = userEvent.setup({ delay: null });
    let allowed = false;
    vi.stubGlobal('fetch', vi.fn(async () => allowed ? json(initial) : json({ detail: 'not found' }, 404)));
    render(<><VideoSearch {...props} /><Toast.Provider /></>);
    await user.type(screen.getByLabelText('作品号'), '123');
    await user.click(screen.getByRole('button', { name: '开始检索' }));
    expect(await screen.findByText('未找到该作品或所属数据集')).toBeVisible();
    expect(screen.queryByText('没有可展示的候选视频')).toBeNull();
    allowed = true;
    await user.click(screen.getByRole('button', { name: '重试检索' }));
    expect(await screen.findByText('TEST 博主')).toBeVisible();
  });

  it('drops stale confirmations and does not issue a write for a new seed', async () => {
    const user = userEvent.setup({ delay: null });
    const calls: [string, RequestInit][] = [];
    vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
      calls.push([path, init]);
      return json(initial);
    }));
    render(<><VideoSearch {...props} /><Toast.Provider /></>);
    await user.type(screen.getByLabelText('作品号'), '123');
    await user.click(screen.getByRole('button', { name: '开始检索' }));
    await screen.findByText('TEST 博主');
    await user.click(screen.getByRole('checkbox', { name: '确认作品 100000' }));
    await user.clear(screen.getByLabelText('作品号'));
    await user.type(screen.getByLabelText('作品号'), '456');
    await user.click(screen.getByRole('button', { name: '开始检索' }));
    expect(screen.getAllByRole('checkbox', { name: /确认作品/ }).every((box) => !(box as HTMLInputElement).checked)).toBe(true);
    expect(calls.filter(([, init]) => (init.method ?? 'GET') !== 'GET')).toHaveLength(0);
  });

  it('aborts an in-flight confirmation when a new seed starts', async () => {
    const user = userEvent.setup({ delay: null });
    let rankInit: RequestInit | undefined;
    vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
      if (path.endsWith('/rank')) {
        rankInit = init;
        return new Promise<Response>((_resolve, reject) => {
          init.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true });
        });
      }
      return json(initial);
    }));
    render(<><VideoSearch {...props} /><Toast.Provider /></>);
    await user.type(screen.getByLabelText('作品号'), '123');
    await user.click(screen.getByRole('button', { name: '开始检索' }));
    await screen.findByText('TEST 博主');
    await user.click(screen.getByRole('checkbox', { name: '确认作品 100000' }));
    await user.click(screen.getByRole('button', { name: '应用确认并生成 100 条' }));
    expect(rankInit).toBeDefined();

    await user.click(screen.getByRole('button', { name: '开始检索' }));

    expect(rankInit?.signal?.aborted).toBe(true);
    await waitFor(() => expect(screen.queryByText('正在应用确认并重排')).toBeNull());
  });

  it('shows small-pool facts without confirmation controls', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ ...initial,
      ranking: 'base-small-pool', candidateCount: 7, nearThreshold: 0.99,
      items: items.slice(0, 7).map((item) => ({ ...item, confirmedAllowed: false })),
    })));
    render(<><VideoSearch {...props} /><Toast.Provider /></>);
    await userEvent.type(screen.getByLabelText('作品号'), '123');
    await userEvent.click(screen.getByRole('button', { name: '开始检索' }));
    expect(await screen.findByText('候选不足 101 个不同文件，返回原始排序')).toBeVisible();
    expect(screen.queryByRole('button', { name: '应用确认并生成 100 条' })).toBeNull();
    expect(screen.queryAllByRole('checkbox', { name: /确认作品/ })).toHaveLength(0);
  });
});

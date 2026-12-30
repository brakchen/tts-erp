import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, expect, it, vi } from 'vitest';
import TemplateImport from './TemplateImport';
import { readFileSync } from 'node:fs';

const disabledStyles = readFileSync('src/pages/media-assets/media-workspace.css', 'utf8');

const root = '/tts';
const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });

function video(path: string) {
  const name = path.split('/').at(-1)!;
  const file = new File(['TEST_' + name], name, { type: 'video/mp4' });
  Object.defineProperty(file, 'webkitRelativePath', { value: path });
  return file;
}

class Upload {
  static instances: Upload[] = [];
  status = 200;
  upload: { onprogress?: (event: ProgressEvent) => void } = {};
  onload?: () => void;
  open = vi.fn();
  setRequestHeader = vi.fn();
  abort() {}
  constructor() { Upload.instances.push(this); }
  send() {}
}

async function finishUpload(count: number) {
  await waitFor(() => expect(Upload.instances.length).toBeGreaterThanOrEqual(count));
  await act(async () => Upload.instances[count - 1]!.onload?.());
}

afterEach(() => {
  toastQueue.clear();
  vi.unstubAllGlobals();
  Upload.instances = [];
});

it('shows an empty import action as visibly disabled', () => {
  render(<><TemplateImport root={root} onClose={vi.fn()} /><Toast.Provider /></>);
  const start = screen.getByRole('button', { name: '开始导入' });
  expect(start).toBeDisabled();
  expect(disabledStyles).toContain('.media-dialog button[data-disabled="true"]');
  expect(disabledStyles).toContain('cursor: not-allowed');
});

it('previews filtered groups and changes their order without requesting before confirmation', async () => {
  const user = userEvent.setup({ delay: null });
  const fetcher = vi.fn();
  vi.stubGlobal('fetch', fetcher);
  render(<><TemplateImport root={root} onClose={vi.fn()} /><Toast.Provider /></>);
  const input = screen.getByLabelText('模板文件夹') as HTMLInputElement;
  expect(input).not.toBeVisible();
  fireEvent.change(input, { target: { files: [
    video('视频素材/短袖模板/模板1/提花_分镜2.mp4'),
    video('视频素材/短袖模板/模板1/提花_分镜1.mp4'),
    video('视频素材/短袖模板/原视频.mp4'),
  ] } });

  expect(await screen.findByText('已识别 1 个模板、2 段视频；忽略 1 个文件。')).toBeVisible();
  const clips = within(screen.getByRole('list', { name: '短袖模板 / 模板1 片段' }));
  expect(clips.getAllByRole('listitem').map((row) => row.textContent)).toEqual([
    expect.stringContaining('提花_分镜1.mp4'), expect.stringContaining('提花_分镜2.mp4'),
  ]);
  await user.click(screen.getByRole('button', { name: '下移 提花_分镜1.mp4' }));
  expect(clips.getAllByRole('listitem').map((row) => row.textContent)).toEqual([
    expect.stringContaining('提花_分镜2.mp4'), expect.stringContaining('提花_分镜1.mp4'),
  ]);
  expect(fetcher).not.toHaveBeenCalled();
});

it('resumes the same pack after an uncertain create without reuploading confirmed clips', async () => {
  const user = userEvent.setup({ delay: null });
  const names = new Map([['提花_分镜1.mp4', 1], ['提花_分镜2.mp4', 2]]);
  const packBodies: Record<string, unknown>[] = [];
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/assets/upload-url')) {
      const input = JSON.parse(String(init.body));
      const id = names.get(input.filename)!;
      return json({
        asset_id: id, object_key: 'TEST_' + id, upload_url: 'https://minio.test/TEST_' + id,
        upload_expires_at: '2099-01-01T00:00:00Z', required_headers: { 'Content-Type': 'video/mp4' },
      }, 201);
    }
    if (url.includes('/assets/') && url.endsWith('/confirm')) {
      const id = Number(url.match(/assets\/(\d+)\/confirm/)![1]);
      return json({ asset_id: id, status: 'ready', object_key: 'TEST_' + id, size_bytes: 3, content_type: 'video/mp4' });
    }
    if (url.endsWith('/packs')) {
      const body = JSON.parse(String(init.body));
      packBodies.push(body);
      return packBodies.length === 1 ? json({}, 503) : json({ packId: 9, name: body.name, videoCount: 2 }, 201);
    }
    throw new Error('Unexpected request: ' + url);
  });
  vi.stubGlobal('fetch', fetcher);
  vi.stubGlobal('XMLHttpRequest', Upload);
  const onClose = vi.fn();
  render(<><TemplateImport root={root} onClose={onClose} /><Toast.Provider /></>);
  fireEvent.change(screen.getByLabelText('模板文件夹'), { target: { files: [
    video('视频素材/短袖模板/模板1/提花_分镜1.mp4'),
    video('视频素材/短袖模板/模板1/提花_分镜2.mp4'),
  ] } });
  await user.click(await screen.findByRole('button', { name: '开始导入' }));
  await finishUpload(1);
  await finishUpload(2);
  await screen.findByRole('button', { name: '继续导入' });
  expect(packBodies).toHaveLength(1);
  await user.click(screen.getByRole('button', { name: '继续导入' }));
  expect(await screen.findByText('已完成 1 个模板。')).toBeVisible();

  expect(packBodies).toHaveLength(2);
  expect(packBodies[0]).toEqual(packBodies[1]);
  expect(packBodies[0]).toMatchObject({ name: '短袖模板 / 模板1', assetIds: ['1', '2'] });
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/assets/upload-url'))).toHaveLength(2);
  expect(Upload.instances).toHaveLength(2);
  await user.click(screen.getByRole('button', { name: '完成' }));
  expect(onClose).toHaveBeenCalledWith(true);
});

it('identifies a failed clip and allows skipping it before continuing', async () => {
  const user = userEvent.setup({ delay: null });
  const packBodies: Record<string, unknown>[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/assets/upload-url')) {
      const input = JSON.parse(String(init.body));
      if (input.filename === '提花_分镜1.mp4') return json({ detail: 'TEST_rejected' }, 400);
      return json({
        asset_id: 2, object_key: 'TEST_2', upload_url: 'https://minio.test/TEST_2',
        upload_expires_at: '2099-01-01T00:00:00Z', required_headers: { 'Content-Type': 'video/mp4' },
      }, 201);
    }
    if (url.endsWith('/assets/2/confirm')) {
      return json({ asset_id: 2, status: 'ready', object_key: 'TEST_2', size_bytes: 3, content_type: 'video/mp4' });
    }
    if (url.endsWith('/packs')) {
      const body = JSON.parse(String(init.body));
      packBodies.push(body);
      return json({ packId: 9, name: body.name, videoCount: 1 }, 201);
    }
    throw new Error('Unexpected request: ' + url);
  }));
  vi.stubGlobal('XMLHttpRequest', Upload);
  render(<><TemplateImport root={root} onClose={vi.fn()} /><Toast.Provider /></>);
  fireEvent.change(screen.getByLabelText('模板文件夹'), { target: { files: [
    video('视频素材/短袖模板/模板1/提花_分镜1.mp4'),
    video('视频素材/短袖模板/模板1/提花_分镜2.mp4'),
  ] } });
  await user.click(await screen.findByRole('button', { name: '开始导入' }));

  expect(await screen.findByText('失败位置：短袖模板 / 模板1 / 提花_分镜1.mp4')).toBeVisible();
  await user.click(screen.getByRole('button', { name: '移除 提花_分镜1.mp4' }));
  await user.click(screen.getByRole('button', { name: '继续导入' }));
  await finishUpload(1);
  expect(await screen.findByText('已完成 1 个模板。')).toBeVisible();
  expect(packBodies[0]).toMatchObject({ assetIds: ['2'] });
});

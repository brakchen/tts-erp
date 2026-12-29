import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, expect, it, vi } from 'vitest';
import CaptionUpload from './CaptionUpload';

const transfer = vi.hoisted(() => vi.fn());
vi.mock('./api/file-transfer', () => ({ transferMediaFile: transfer }));

afterEach(() => { toastQueue.clear(); vi.unstubAllGlobals(); transfer.mockReset(); });

it('uploads one WebVTT file and returns the confirmed caption', async () => {
  const user = userEvent.setup({ delay: null });
  const completed = vi.fn();
  const fetcher = vi.fn(async (url: string, init: RequestInit = {}) => {
    if (url.endsWith('/caption/upload-url')) return new Response(JSON.stringify({
      artifact_id: 'a', object_key: 'k.vtt', upload_url: 'https://media.test/upload',
      upload_expires_at: '2026-01-01T00:15:00Z', required_headers: { 'Content-Type': 'text/vtt' },
    }));
    if (url.endsWith('/caption/confirm')) return new Response(JSON.stringify({
      captionUrl: 'https://media.test/k.vtt', captionLanguage: 'zh-CN',
    }));
    throw new Error('TEST unexpected request');
  });
  vi.stubGlobal('fetch', fetcher);
  transfer.mockResolvedValue(undefined);
  render(<><CaptionUpload root="/tts" path="/v2/runninghub/jobs/j/artifacts/a/caption" idField="artifact_id" onComplete={completed} /><Toast.Provider /></>);
  const file = new File(['WEBVTT\n\n00:00.000 --> 00:01.000\nTEST'], 'TEST.vtt', { type: 'text/vtt' });
  fireEvent.change(screen.getByLabelText('字幕文件'), { target: { files: [file] } });
  await user.click(screen.getByRole('button', { name: '上传字幕' }));
  await waitFor(() => expect(completed).toHaveBeenCalledWith({ url: 'https://media.test/k.vtt', language: 'zh-CN' }));
  expect(transfer).toHaveBeenCalledOnce();
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual([
    '/tts/v2/runninghub/jobs/j/artifacts/a/caption/upload-url',
    '/tts/v2/runninghub/jobs/j/artifacts/a/caption/confirm',
  ]);
});

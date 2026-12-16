import { useEffect, useRef, useState } from 'react';
import { Button, Input, Label, TextField } from '@heroui/react';
import { requestJson } from './api/client';
import { transferMediaFile, type FileUploadTicket } from './api/file-transfer';
import { useOperationToast } from './operation-toast';

function decodeTicket(value: unknown, idField: string): FileUploadTicket {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('字幕上传票据格式无效');
  const row = value as Record<string, unknown>;
  const id = row[idField];
  if ((typeof id !== 'string' && typeof id !== 'number') || typeof row.object_key !== 'string'
    || typeof row.upload_url !== 'string' || typeof row.upload_expires_at !== 'string'
    || !row.required_headers || typeof row.required_headers !== 'object' || Array.isArray(row.required_headers)) {
    throw new Error('字幕上传票据格式无效');
  }
  const url = new URL(row.upload_url);
  if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) throw new Error('字幕上传地址无效');
  const headers = Object.fromEntries(Object.entries(row.required_headers).map(([key, item]) => {
    if (typeof item !== 'string') throw new Error('字幕上传票据格式无效');
    return [key, item];
  }));
  return { assetId: String(id), objectKey: row.object_key, uploadUrl: row.upload_url, uploadExpiresAt: row.upload_expires_at, requiredHeaders: headers };
}

function decodeConfirmed(value: unknown): { url: string; language: string } {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('字幕确认响应格式无效');
  const row = value as Record<string, unknown>;
  if (typeof row.captionUrl !== 'string' || !row.captionUrl || typeof row.captionLanguage !== 'string' || !row.captionLanguage) {
    throw new Error('字幕确认响应格式无效');
  }
  return { url: row.captionUrl, language: row.captionLanguage };
}

export default function CaptionUpload({ root, path, idField, onComplete }: {
  root: string;
  path: string;
  idField: 'asset_id' | 'artifact_id';
  onComplete: (caption: { url: string; language: string }) => void;
}) {
  const [file, setFile] = useState<File>();
  const [language, setLanguage] = useState('zh-CN');
  const [pending, setPending] = useState(false);
  const controller = useRef<AbortController | undefined>(undefined);
  const lock = useRef(false);
  const notify = useOperationToast();
  useEffect(() => () => controller.current?.abort(), []);

  async function submit() {
    if (!file || lock.current) return;
    if (file.size === 0 || file.size > 1024 * 1024 || !file.name.toLowerCase().endsWith('.vtt')) {
      notify.warning('请选择不超过 1 MiB 的 WebVTT 文件');
      return;
    }
    const content = await file.text();
    if (!(content.startsWith('WEBVTT') || content.startsWith('\ufeffWEBVTT'))) {
      notify.warning('文件缺少 WEBVTT 标头，请选择有效字幕文件');
      return;
    }
    lock.current = true;
    setPending(true);
    const current = new AbortController();
    controller.current = current;
    const close = notify.pending('正在上传字幕');
    try {
      const ticket = decodeTicket((await requestJson<unknown>(root, `${path}/upload-url`, {
        method: 'POST', body: JSON.stringify({ sizeBytes: file.size, language }), signal: current.signal,
      })).data, idField);
      await transferMediaFile(ticket, file, current);
      const caption = decodeConfirmed((await requestJson<unknown>(root, `${path}/confirm`, {
        method: 'POST', body: JSON.stringify({ sizeBytes: file.size, language }), signal: current.signal,
      })).data);
      onComplete(caption);
      notify.success('字幕已更新');
    } catch {
      notify.failure('字幕结果未确认', '请刷新当前记录核对，不要自动重试。', { uncertain: true });
    } finally {
      close();
      controller.current = undefined;
      lock.current = false;
      setPending(false);
    }
  }

  return <div className="media-stack">
    <label className="media-upload-file"><span>字幕文件<input aria-label="字幕文件" type="file" accept=".vtt,text/vtt" disabled={pending} onChange={(event) => setFile(event.currentTarget.files?.[0])} /></span></label>
    <TextField value={language} onChange={setLanguage} isDisabled={pending} isRequired>
      <Label>字幕语言</Label><Input aria-label="字幕语言" maxLength={35} />
    </TextField>
    <Button isPending={pending} isDisabled={!file || pending} onPress={() => { void submit(); }}>上传字幕</Button>
  </div>;
}

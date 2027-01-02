import { ReadToast, useProgressToast } from '../../shared/read-toast';
import { NoticeToast } from '../../shared/notice-toast';
import { useEffect, useId, useRef, useState, type ChangeEvent } from 'react';
import { Button, Input, Label, Modal, ProgressBar, TextField } from '@heroui/react';
import { ApiError } from '../../shared/api/client';
import type { FrontendBootstrap } from '../../shared/contracts';
import { decodeAssetList, displayBytes, type UploadTicket } from './contracts';
import { UploadTags } from './TagEditor';
import { DiscardDialog, MediaAria, mediaError, mediaRequest, uncertainResult, useLeaveGuard, useRestoreFocus } from './media-ui';
import { confirmUpload, imageTypes, maximumImageBytes, maximumVideoBytes, requestUpload, transferMediaFile, videoTypes } from './media-upload';

const acceptedTypes = (imageTypes + ',' + videoTypes).split(',');
const keywordLimit = 120;
const uploadLimits = `支持 JPEG、PNG、WebP、GIF 图片（单个不超过 ${displayBytes(maximumImageBytes)}）与 MP4、WebM、MOV 视频（单个不超过 ${displayBytes(maximumVideoBytes)}），可一次选择多个文件。`;
type Phase = 'draft' | 'preparing' | 'sending' | 'confirming' | 'prepare-error' | 'send-error' | 'confirm-error' | 'restart';
type Step = 'done' | 'stop';

function LocalFilePreview({ file }: { file: File }) {
  const [preview, setPreview] = useState<{ file: File; url: string | null; failed: boolean }>();
  useEffect(() => {
    let url: string;
    try { url = URL.createObjectURL(file); }
    catch { setPreview({ file, url: null, failed: true }); return; }
    setPreview({ file, url, failed: false });
    return () => URL.revokeObjectURL(url);
  }, [file]);
  const current = preview?.file === file ? preview : undefined;
  function failed() { setPreview((previous) => previous?.file === file ? { ...previous, failed: true } : previous); }
  return <section aria-label="上传前本地预览">
    {!current ? <ReadToast loading title="正在准备本地预览…" /> : current.failed || !current.url
      ? <NoticeToast source="media-local-preview" title="暂时无法预览所选文件。你可以继续上传，或重新选择文件。" tone="warning" timeout={0} />
      : <div className="media-preview media-preview-upload">
          {file.type.startsWith('video/')
            ? <video src={current.url} aria-label={'本地视频预览 ' + file.name} controls preload="metadata" playsInline onError={failed} />
            : <img src={current.url} alt={'本地图片预览 ' + file.name} onError={failed} />}
        </div>}
  </section>;
}

export default function UploadAsset({ bootstrap, onClose, onComplete }: {
  bootstrap: FrontendBootstrap;
  onClose: (completedAssetId?: string) => void;
  onComplete: (assetId: string, filename: string) => void;
}) {
  const formId = useId();
  const [file, setFile] = useState<File>();
  const [pending, setPending] = useState<File[]>([]);
  const pendingRef = useRef<File[]>([]);
  const fileInput = useRef<HTMLInputElement>(null);
  const [customFilename, setCustomFilename] = useState<string>();
  const filename = customFilename ?? file?.name.slice(0, 255) ?? '';
  const [tags, setTags] = useState<string[]>([]);
  const [ticket, setTicket] = useState<UploadTicket>();
  const [phase, setPhase] = useState<Phase>('draft');
  const [progress, setProgress] = useState(0);
  const [error, setError] = useState('');
  const [prepareUncertain, setPrepareUncertain] = useState(false);
  const [discard, setDiscard] = useState(false);
  const [duplicates, setDuplicates] = useState<string[]>([]);
  const busy = useRef(false);
  const putUncertain = useRef(false);
  const transfer = useRef<AbortController | undefined>(undefined);
  const duplicateCheck = useRef(0);
  const pendingUpload = phase === 'preparing' || phase === 'sending' || phase === 'confirming';
  const root = bootstrap.rootPath;
  useRestoreFocus();
  useProgressToast(
    phase === 'preparing' ? '正在准备上传…'
      : phase === 'sending' ? (progress === 100 ? '文件已发送，等待存储响应…' : '正在传输文件')
      : phase === 'confirming' ? '传输完成，正在确认入库' : ''
  );

  useLeaveGuard(Boolean(file || filename.trim() || tags.length) || pendingUpload);
  useEffect(() => () => {
    duplicateCheck.current += 1;
    transfer.current?.abort();
  }, []);

  function updatePending(next: File[]) {
    pendingRef.current = next;
    setPending(next);
  }

  function close() {
    if (busy.current) return;
    if (file || filename.trim() || tags.length) setDiscard(true);
    else onClose();
  }

  // Duplicate names are a hint only: a failed lookup never blocks the upload.
  async function checkDuplicates(files: File[]) {
    const token = ++duplicateCheck.current;
    setDuplicates([]);
    const names = [...new Set(files
      .map((item) => item.name.slice(0, 255))
      .filter((name) => name.length <= keywordLimit))];
    if (!names.length) return;
    const found: string[] = [];
    for (const name of names) {
      try {
        const list = await mediaRequest(root, '/assets?keyword=' + encodeURIComponent(name) + '&limit=50', decodeAssetList);
        if (token !== duplicateCheck.current) return;
        if (list.items.some((item) => item.filename === name)) found.push(name);
      } catch { /* ignore: the hint is optional */ }
    }
    if (token === duplicateCheck.current) setDuplicates(found);
  }

  function selectFile(event: ChangeEvent<HTMLInputElement>) {
    const input = event.currentTarget;
    const chosen = Array.from(input.files ?? []);
    if (!chosen.length) return;
    setTicket(undefined);
    setPrepareUncertain(false);
    setPhase('draft');
    const unsupported = chosen.find((item) => !item.size || !acceptedTypes.includes(item.type));
    if (unsupported) {
      input.value = '';
      setFile(undefined);
      updatePending([]);
      setDuplicates([]);
      duplicateCheck.current += 1;
      setError(unsupported.size
        ? '不支持此文件格式。请选择 JPEG、PNG、WebP、GIF、MP4、WebM 或 MOV 文件。'
        : '请选择非空的文件。');
      return;
    }
    const [first, ...rest] = chosen;
    setFile(first);
    updatePending(rest);
    setCustomFilename((current) => current?.trim() ? current : undefined);
    setError('');
    input.value = '';
    void checkDuplicates(chosen);
  }

  async function confirmStep(current: UploadTicket, name: string): Promise<Step> {
    setPhase('confirming');
    try {
      await confirmUpload(root, current);
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 409 && (failure.detail === 'UPLOAD_NOT_FOUND' || failure.detail === 'SIZE_MISMATCH')) {
        const canRetryTransfer = putUncertain.current && Date.parse(current.uploadExpiresAt) > Date.now();
        setError(failure.detail === 'UPLOAD_NOT_FOUND' ? '对象存储中尚未找到此文件。' : '文件大小校验未通过，请重新传输。');
        setPhase(canRetryTransfer ? 'send-error' : 'restart');
      } else {
        setError(mediaError(failure, true));
        setPhase('confirm-error');
      }
      return 'stop';
    }
    putUncertain.current = false;
    const rest = pendingRef.current;
    if (rest.length) {
      const [next, ...tail] = rest;
      updatePending(tail);
      setFile(next);
      setCustomFilename(undefined);
      setTicket(undefined);
      setPrepareUncertain(false);
      setPhase('draft');
      setProgress(0);
      setError('');
      return uploadFile(next, next.name.slice(0, 255));
    }
    onComplete(current.assetId, name);
    return 'done';
  }

  async function transferAndConfirm(current: UploadTicket, source: File, name: string): Promise<Step> {
    setPhase('sending');
    setProgress(0);
    try {
      const controller = new AbortController();
      transfer.current = controller;
      await transferMediaFile(current, source, controller, setProgress);
    } catch (failure) {
      putUncertain.current = true;
      setError(mediaError(failure, true));
      setPhase('send-error');
      return 'stop';
    } finally {
      transfer.current = undefined;
    }
    putUncertain.current = false;
    return confirmStep(current, name);
  }

  async function uploadFile(source: File, name: string): Promise<Step> {
    setPhase('preparing');
    let next: UploadTicket;
    try {
      next = await requestUpload(root, source, name, tags);
    } catch (failure) {
      setPrepareUncertain(uncertainResult(failure));
      setError(mediaError(failure, true));
      setPhase('prepare-error');
      return 'stop';
    }
    setTicket(next);
    return transferAndConfirm(next, source, name);
  }

  async function run(operation: () => Promise<unknown>) {
    if (busy.current) return;
    busy.current = true;
    setError('');
    try { await operation(); }
    finally { busy.current = false; }
  }

  const editable = phase === 'draft' || phase === 'prepare-error' || phase === 'restart';
  const phaseTitle = phase === 'send-error' ? '文件传输结果尚未确认'
    : phase === 'confirm-error' ? '已发送文件，入库状态待核对' : '';
  const phaseDescription = phase === 'send-error' ? '先检查原记录是否可以入库，也可重试同一个上传。'
    : phase === 'confirm-error' ? '重试确认会继续处理原记录。' : '';
  const noticeDescription = [phaseDescription, phaseTitle && error,
    phase === 'prepare-error' && prepareUncertain ? '上传准备结果未确认。再次开始前请在资产库核对同名记录。' : '',
  ].filter(Boolean).join('；');
  const duplicateTitle = duplicates.length === 0 ? ''
    : duplicates.length === 1 ? `「${duplicates[0]}」与库内已有素材同名，仍可继续上传。`
    : `${duplicates.length} 个文件与库内已有素材同名：${duplicates.join('、')}，仍可继续上传。`;
  return <>
    <Modal.Backdrop isOpen isDismissable={false} isKeyboardDismissDisabled={pendingUpload || discard}
      onOpenChange={(open) => { if (!open) close(); }}>
      <Modal.Container size="lg" scroll="inside">
        <Modal.Dialog className="media-dialog">
          <MediaAria />
          <Modal.Header>
            <Modal.Heading>上传素材</Modal.Heading>
            <p className="text-sm text-muted">上传后添加到全局素材库。</p>
            <p className="text-sm text-muted">{uploadLimits}</p>
          </Modal.Header>
          <Modal.Body>
            <form id={formId} className="media-form" onSubmit={(event) => {
              event.preventDefault();
              if (editable && file?.size) void run(() => uploadFile(file, filename.trim()));
            }}>
              <TextField value={filename} onChange={setCustomFilename} isDisabled={!editable}>
                <Label>素材名称</Label><Input maxLength={255} autoFocus />
              </TextField>
              <div className="media-upload-file">
                <span className={file ? undefined : 'text-muted'}>{file?.name ?? '图片或视频'}</span>
                <input ref={fileInput} type="file" hidden multiple aria-label="素材文件" accept={acceptedTypes.join(',')}
                  disabled={!editable} onChange={selectFile} />
                <Button type="button" variant="secondary" isDisabled={!editable} onPress={() => fileInput.current?.click()}>
                  {file ? '更换文件' : '上传文件'}
                </Button>
              </div>
              {pending.length > 0 && <p role="status" className="media-upload-pending">另有 {pending.length} 个文件等待上传。</p>}
              {file && <LocalFilePreview file={file} />}
              <UploadTags root={root} selected={tags} onChange={setTags} disabled={!editable} />
              <NoticeToast source="media-upload-duplicate" title={duplicateTitle} tone="warning" timeout={0} />
              {phase === 'sending' && <>
                <ProgressBar aria-label="传输进度" maxValue={100} value={progress}>
                  <ProgressBar.Output /><ProgressBar.Track /><ProgressBar.Fill />
                </ProgressBar>
                <Button variant="secondary" onPress={() => transfer.current?.abort()}>中止传输</Button>
              </>}
              {phase === 'confirming' && <>
                <ProgressBar aria-label="传输完成" maxValue={100} value={100}>
                  <ProgressBar.Output /><ProgressBar.Track /><ProgressBar.Fill />
                </ProgressBar>
              </>}
              <NoticeToast source="media-upload-feedback" title={phaseTitle || error} description={noticeDescription} tone="warning" timeout={0} />
            </form>
          </Modal.Body>
          <Modal.Footer className="flex-wrap">
            {!pendingUpload && <Button variant="secondary" onPress={close}>取消</Button>}
            {editable && <Button type="submit" form={formId} isDisabled={!file?.size || !filename.trim()}>
              {phase === 'restart' ? '重新上传文件' : '开始上传'}
            </Button>}
            {(phase === 'send-error' || phase === 'confirm-error') && ticket && <Button onPress={() => void run(() => confirmStep(ticket, filename))}>
              {phase === 'send-error' ? '检查并确认入库' : '重试入库'}
            </Button>}
            {phase === 'send-error' && ticket && file && <Button variant="secondary" onPress={() => {
              if (Date.parse(ticket.uploadExpiresAt) <= Date.now()) {
                setError('原上传地址已过期，请重新上传文件。');
                setPhase('restart');
                return;
              }
              void run(() => transferAndConfirm(ticket, file, filename));
            }}>重试原文件传输</Button>}
          </Modal.Footer>
        </Modal.Dialog>
      </Modal.Container>
    </Modal.Backdrop>
    <DiscardDialog open={discard} onKeep={() => setDiscard(false)} onDiscard={() => onClose()}
      description={ticket ? '结束后会丢弃本次上传的本地进度。请在资产库核对已完成的记录。' : '所选文件和填写的名称将清除。'} />
  </>;
}

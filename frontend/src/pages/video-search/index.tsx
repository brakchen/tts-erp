import { Button, Checkbox, Chip, Input, Label, TextField } from '@heroui/react';
import { useEffect, useMemo, useRef, useState, type ChangeEvent, type FormEvent } from 'react';
import { ApiError, requestJson } from '../../shared/api/client';
import { pathFor } from '../../shared/api/paths';
import type { PageProps } from '../../shared/contracts';
import { useOperationToast } from '../../shared/operation-toast';
import { ReadToast, useLoadingToast } from '../../shared/read-toast';
import {
  decodeDriveLinkResponse, decodeSearchResponse, decodeUploadSearchResponse,
  type DriveLinkResponse, type SearchItem, type SearchResponse, type UploadSearchResponse,
} from './contracts';
import './video-search.css';

const acceptedTypes = ['image/jpeg', 'image/png', 'image/webp', 'video/mp4', 'video/webm', 'video/quicktime'];
const maxFileBytes = 64 * 1024 * 1024;

function uploadErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) return '检索失败，请重试';
  if (error.status === 403) return '当前账号没有同款检索权限';
  if (error.status === 413) return '图片或视频不能超过 64 MiB';
  if (error.status === 415) return '请选择 JPEG、PNG、WebP、MP4、WebM 或 MOV 文件';
  if (error.status === 422) return '无法解码该图片或视频，请更换文件';
  if (error.status === 429) return '请求过于频繁，请稍后重试';
  return '向量化或检索服务暂时不可用，请重试';
}

function driveErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) return '分享链接创建失败，请重试';
  if (error.status === 404) return '该作品尚未建立 Drive 原片索引';
  if (error.status === 403) return '当前账号或 Drive 授权不允许分享该文件';
  if (error.status === 409) return 'Drive 原片索引不唯一，请先核对';
  if (error.status === 429) return '请求过于频繁，请稍后重试';
  return 'Drive 分享服务暂时不可用，请重试';
}

function LocalFilePreview({ file }: { file: File }) {
  const [preview, setPreview] = useState<{ file: File; url: string; failed: boolean }>();
  useEffect(() => {
    const url = URL.createObjectURL(file);
    setPreview({ file, url, failed: false });
    return () => URL.revokeObjectURL(url);
  }, [file]);
  const current = preview?.file === file ? preview : undefined;
  if (!current) return null;
  if (current.failed) return <p className="video-preview-fallback">暂时无法预览，仍可上传检索。</p>;
  return <div className="video-upload-preview">
    {file.type.startsWith('video/')
      // biome-ignore lint/a11y/useMediaCaption: 这是上传前本地文件的临时预览（URL.createObjectURL），没有字幕来源；仓库没有字幕文件，加空 <track> 是假数据。
      ? <video src={current.url} aria-label={`本地视频预览 ${file.name}`} controls preload="metadata" playsInline onError={() => setPreview({ ...current, failed: true })} />
      : <img src={current.url} alt={`本地图片预览 ${file.name}`} onError={() => setPreview({ ...current, failed: true })} />}
  </div>;
}

function errorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) return '检索失败，请重试';
  if (error.status === 404) return '未找到该作品或所属数据集';
  if (error.status === 409) return '快照已变化，请重新检索';
  if (error.status === 422) return '作品号或确认项不符合要求，请核对首屏前 20 条';
  if (error.status === 403) return '当前账号没有同款检索权限';
  if (error.status === 429) return '请求过于频繁，请稍后重试';
  return '检索服务暂时不可用，请重试';
}

function ResultCard({ item, root, confirmed, onConfirm, onCopy, onDriveLink, canShare }: {
  item: SearchItem;
  root: string;
  confirmed: boolean;
  onConfirm?: () => void;
  onCopy: (value: string, kind?: string) => void;
  onDriveLink: (id: string) => Promise<DriveLinkResponse>;
  canShare: boolean;
}) {
  const notify = useOperationToast();
  const [drive, setDrive] = useState<DriveLinkResponse>();
  const [creating, setCreating] = useState(false);
  const [previewFailed, setPreviewFailed] = useState(false);
  async function createLink() {
    setCreating(true);
    try { setDrive(await onDriveLink(item.awemeId)); }
    catch (error) { notify.failure(driveErrorMessage(error)); }
    finally { setCreating(false); }
  }
  return <li className="video-result-card">
    <div className="video-result-heading">
      <span className="video-rank">#{item.rank}</span>
      {item.replacedByFeedback && <Chip size="sm" className="video-feedback-chip"><Chip.Label>反馈补入</Chip.Label></Chip>}
    </div>
    <div className="video-result-preview">
      {previewFailed
        ? <span>预览加载失败</span>
        : <img
            src={pathFor(root, `/v2/video-search/thumbnail?awemeId=${encodeURIComponent(item.awemeId)}`)}
            alt={`视频预览 ${item.awemeId}`}
            loading="lazy"
            onError={() => setPreviewFailed(true)}
          />}
    </div>
    <div className="video-aweme" title={item.awemeId}>{item.awemeId}</div>
    {item.author && <div className="video-result-author">{item.author}</div>}
    <div className="video-result-meta">向量余弦 {item.similarity.toFixed(4)}</div>
    <div className="video-result-actions">
      {item.confirmedAllowed && <Checkbox aria-label={`确认作品 ${item.awemeId}`} isSelected={confirmed} onChange={onConfirm}>
        <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
      </Checkbox>}
      <Button size="sm" variant="ghost" aria-label={`复制作品号 ${item.awemeId}`} onPress={() => onCopy(item.awemeId)}>复制作品号</Button>
      {drive
        ? <>
            <a className="video-share-link" href={drive.driveUrl} target="_blank" rel="noopener noreferrer">打开分享链接</a>
            <Button size="sm" variant="ghost" aria-label={`复制分享链接 ${item.awemeId}`} onPress={() => onCopy(drive.driveUrl, '分享链接')}>复制链接</Button>
          </>
        : canShare && <Button size="sm" variant="ghost" aria-label={`创建公开链接 ${item.awemeId}`} isPending={creating} onPress={createLink}>创建公开链接</Button>}
    </div>
  </li>;
}

export default function VideoSearch({ bootstrap }: PageProps) {
  const root = bootstrap.rootPath;
  const canShare = Boolean(bootstrap.roleCapabilities?.readwrite);
  const notify = useOperationToast();
  const [file, setFile] = useState<File>();
  const fileInput = useRef<HTMLInputElement>(null);
  const [upload, setUpload] = useState<UploadSearchResponse>();
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | undefined>(undefined);
  const uploadRequestId = useRef(0);
  const activeUpload = useRef<AbortController | undefined>(undefined);
  const [awemeId, setAwemeId] = useState('');
  const [near, setNear] = useState(false);
  const [base, setBase] = useState<SearchResponse>();
  const [ranked, setRanked] = useState<SearchResponse>();
  const [mode, setMode] = useState<'frozen' | 'base'>('frozen');
  const [confirmed, setConfirmed] = useState<Set<string>>(new Set());
  const [loading, setLoading] = useState(false);
  const [applying, setApplying] = useState(false);
  const [error, setError] = useState<string | undefined>(undefined);
  const requestId = useRef(0);
  const activeRequest = useRef<AbortController | undefined>(undefined);
  useEffect(() => () => {
    requestId.current += 1;
    uploadRequestId.current += 1;
    activeRequest.current?.abort();
    activeUpload.current?.abort();
  }, []);
  useLoadingToast(loading, '正在检索视频');
  useLoadingToast(uploading, '正在向量化并检索');
  useLoadingToast(applying, '正在应用确认并重排');

  const current = useMemo(() => mode === 'base' ? base : ranked ?? base, [mode, base, ranked]);
  const firstTwenty = useMemo(() => base?.items.filter((item) => item.confirmedAllowed) ?? [], [base]);

  function selectFile(event: ChangeEvent<HTMLInputElement>) {
    const input = event.currentTarget;
    const next = input.files?.[0];
    uploadRequestId.current += 1;
    activeUpload.current?.abort();
    setUploading(false);
    setUpload(undefined);
    setUploadError(undefined);
    if (!next) return;
    if (!acceptedTypes.includes(next.type) || !next.size || next.size > maxFileBytes) {
      input.value = '';
      setFile(undefined);
      setUploadError(!next.size
        ? '请选择非空的图片或视频'
        : next.size > maxFileBytes
          ? '图片或视频不能超过 64 MiB'
          : '请选择 JPEG、PNG、WebP、MP4、WebM 或 MOV 文件');
      return;
    }
    setFile(next);
    startUpload(next);
  }

  function startUpload(source: File) {
    const sequence = ++uploadRequestId.current;
    ++requestId.current;
    activeRequest.current?.abort();
    activeUpload.current?.abort();
    setLoading(false);
    setApplying(false);
    setError(undefined);
    const controller = new AbortController();
    activeUpload.current = controller;
    setUploading(true);
    setUploadError(undefined);
    setUpload(undefined);
    setBase(undefined);
    setRanked(undefined);
    setConfirmed(new Set());
    const body = new FormData();
    body.append('file', source);
    void requestJson<UploadSearchResponse>(root, '/v2/video-search/upload?datasetId=sq_v1', {
      method: 'POST', body, signal: controller.signal,
    }, decodeUploadSearchResponse)
      .then(({ data }) => {
        if (sequence === uploadRequestId.current) setUpload(data);
      })
      .catch((failure) => {
        if (sequence === uploadRequestId.current && !controller.signal.aborted) {
          setUploadError(uploadErrorMessage(failure));
        }
      })
      .finally(() => {
        if (sequence === uploadRequestId.current) setUploading(false);
      });
  }

  function startSearch(event?: FormEvent) {
    event?.preventDefault();
    const id = awemeId.trim();
    if (!/^\d+$/.test(id)) {
      notify.warning('请输入纯数字作品号');
      return;
    }
    const sequence = ++requestId.current;
    ++uploadRequestId.current;
    activeRequest.current?.abort();
    activeUpload.current?.abort();
    setUploading(false);
    setApplying(false);
    setUpload(undefined);
    setUploadError(undefined);
    const controller = new AbortController();
    activeRequest.current = controller;
    setLoading(true);
    setError(undefined);
    setBase(undefined);
    setRanked(undefined);
    setConfirmed(new Set());
    setMode('frozen');
    void requestJson<SearchResponse>(root,
      `/v2/video-search/seed?awemeId=${encodeURIComponent(id)}&near=${near}`,
      { signal: controller.signal }, decodeSearchResponse)
      .then(({ data }) => {
        if (sequence !== requestId.current) return;
        setBase(data);
        setRanked(data);
      })
      .catch((failure) => {
        if (sequence === requestId.current && !controller.signal.aborted) setError(errorMessage(failure));
      })
      .finally(() => {
        if (sequence === requestId.current) setLoading(false);
      });
  }

  function applyConfirmation() {
    if (!base) return;
    const sequence = ++requestId.current;
    activeRequest.current?.abort();
    const controller = new AbortController();
    activeRequest.current = controller;
    setApplying(true);
    setError(undefined);
    void requestJson<SearchResponse>(root, '/v2/video-search/rank', {
      method: 'POST',
      body: JSON.stringify({
        awemeId: awemeId.trim(),
        throughPk: base.throughPk,
        near: base.nearThreshold !== null,
        confirmed: firstTwenty.filter((item) => confirmed.has(item.awemeId)).map((item) => item.awemeId),
      }),
      signal: controller.signal,
    }, decodeSearchResponse)
      .then(({ data }) => {
        if (sequence !== requestId.current) return;
        setRanked(data);
        setMode('frozen');
      })
      .catch((failure) => {
        if (sequence === requestId.current && !controller.signal.aborted) setError(errorMessage(failure));
      })
      .finally(() => {
        if (sequence === requestId.current) setApplying(false);
      });
  }

  function toggleConfirmation(id: string) {
    setConfirmed((previous) => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function copy(value: string, kind = '作品号') {
    try {
      await navigator.clipboard.writeText(value);
      notify.success(`${kind}已复制`, value);
    } catch {
      notify.failure(`${kind}复制失败，请手动选择`);
    }
  }

  async function driveLink(awemeId: string) {
    const { data } = await requestJson<DriveLinkResponse>(root, '/v2/video-search/drive-link', {
      method: 'POST', body: JSON.stringify({ awemeId }),
    }, decodeDriveLinkResponse);
    return data;
  }

  const hasConfirmation = confirmed.size > 0;
  const canConfirm = Boolean(base && firstTwenty.length && !applying && !loading);
  return <div className="erp-page video-search-page">
    <section className="video-upload-form" aria-label="上传检索">
      <div className="video-upload-picker">
        <div>
          <h2>上传视频或图片，查找相似视频</h2>
          <p>使用同一 FashionSigLIP 特征检索全库；文件只用于本次向量化，不入库。</p>
        </div>
        <input ref={fileInput} type="file" hidden aria-label="视频或图片" accept={acceptedTypes.join(',')} onChange={selectFile} />
        <Button type="button" variant="secondary" isPending={uploading} onPress={() => {
          if (fileInput.current) fileInput.current.value = '';
          fileInput.current?.click();
        }}>
          {file ? '更换文件' : '上传并检索'}
        </Button>
      </div>
      {file && <div className="video-file-row">
        <span title={file.name}>{file.name}</span>
        <span>{(file.size / 1024 / 1024).toFixed(1)} MiB</span>
      </div>}
      {file && <LocalFilePreview file={file} />}
    </section>
    <ReadToast loading={uploading} title="正在向量化并检索" error={uploadError}
      retry={file ? () => startUpload(file) : undefined} retryLabel="重试上传检索" />
    <form className="video-search-form" onSubmit={startSearch}>
      <TextField value={awemeId} onChange={setAwemeId} isRequired>
        <Label>作品号</Label>
        <Input placeholder="例如 7627984850598792475" maxLength={32} inputMode="numeric" autoComplete="off" />
      </TextField>
      <Checkbox isSelected={near} onChange={setNear}>
        <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
        <span>折叠高度近似（0.99）</span>
      </Checkbox>
      <Button type="submit" isPending={loading}>开始检索</Button>
    </form>
    <ReadToast loading={loading} title="正在检索视频" error={error} retry={startSearch} retryLabel="重试检索" />
    {!base && !upload && !loading && !uploading && !error && !uploadError && <section className="video-search-intro" aria-label="检索步骤">
      <h2>从一段视频或一张图片开始</h2>
      <ol><li>选择本地文件后自动上传并检索。</li><li>直接查看相似视频预览和相似度。</li><li>需要原片时创建并打开 Drive 分享链接。</li></ol>
    </section>}
    {upload && <section className="video-search-summary" aria-label="上传检索范围">
      <div><span>范围</span><strong>全库视频</strong></div>
      <div><span>作品数</span><strong>{upload.totalWorks}</strong></div>
      <div><span>独立文件</span><strong>{upload.distinctFiles}</strong></div>
      <div><span>返回</span><strong>{upload.items.length}</strong></div>
      <div><span>快照行 {upload.throughPk}</span><span>{upload.mediaKind === 'image' ? '图片查询' : '视频查询'}</span></div>
      <a href={upload.driveIndexUrl} target="_blank" rel="noopener noreferrer">打开原片索引</a>
    </section>}
    {upload && <section className="video-result-section" aria-busy={uploading}>
      <p className="video-pool-note">按查询向量余弦从高到低，已折叠相同文件</p>
      {upload.items.length === 0 && <p className="video-pool-note">没有可展示的候选视频</p>}
      <ol className="video-result-list" aria-label="上传视频检索结果">
        {upload.items.map((item) => <ResultCard key={item.awemeId} item={item} root={root}
          confirmed={false} onCopy={copy} onDriveLink={driveLink} canShare={canShare} />)}
      </ol>
    </section>}
    {base && <section className="video-search-summary" aria-label="检索范围">
      <div><span>博主</span><strong>{base.author}</strong></div>
      <div><span>作品数</span><strong>{base.totalWorks}</strong></div>
      <div><span>独立文件</span><strong>{base.distinctFiles}</strong></div>
      <div><span>候选</span><strong>{base.candidateCount}</strong></div>
      <div><span>快照行 {base.throughPk}</span><span>冻结 v{base.rankerVersion}</span></div>
      <a href={base.driveIndexUrl} target="_blank" rel="noopener noreferrer">打开原片索引</a>
    </section>}
    {base && <section className="video-result-section" aria-busy={applying || loading}>
      <div className="video-result-toolbar">
        <fieldset className="video-mode-actions" aria-label="排序方式">
          <Button variant={mode === 'base' ? 'primary' : 'secondary'} aria-pressed={mode === 'base'} onPress={() => setMode('base')}>原排序</Button>
          <Button variant={mode === 'frozen' ? 'primary' : 'secondary'} aria-pressed={mode === 'frozen'} onPress={() => setMode('frozen')}>冻结版 {base.rankerVersion}</Button>
        </fieldset>
        {firstTwenty.length > 0 && <div className="video-confirm-actions">
          <Button size="sm" variant="secondary" onPress={() => setConfirmed(new Set(firstTwenty.map((item) => item.awemeId)))}>全选首屏</Button>
          <Button size="sm" variant="ghost" isDisabled={!hasConfirmation} onPress={() => setConfirmed(new Set())}>清空确认</Button>
          <Button size="sm" isDisabled={!canConfirm || !hasConfirmation} isPending={applying} onPress={applyConfirmation}>应用确认并生成 100 条</Button>
        </div>}
      </div>
      {base.ranking === 'base-small-pool' && <p className="video-pool-note">候选不足 101 个不同文件，返回原始排序</p>}
      {hasConfirmation && <p className="video-confirm-count" role="status">已确认 {confirmed.size} 条同款</p>}
      {current && current.items.length === 0 && <p className="video-pool-note">没有可展示的候选视频</p>}
      <ol className="video-result-list" aria-label="视频检索结果">
        {current?.items.map((item) => <ResultCard key={item.awemeId} item={item} root={root}
          confirmed={confirmed.has(item.awemeId)} onConfirm={() => toggleConfirmation(item.awemeId)} onCopy={copy} onDriveLink={driveLink} canShare={canShare} />)}
      </ol>
    </section>}
  </div>;
}

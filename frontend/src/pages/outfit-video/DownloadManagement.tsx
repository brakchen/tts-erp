import { Button, Chip } from '@heroui/react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useOperationToast } from '../../shared/operation-toast';
import { ReadToast } from '../../shared/read-toast';
import { displayBytes } from '../media-assets/contracts';
import { decodeDownloads, decodeExport, type ExportResult } from './contracts';
import { command, errorText, isUncertainWriteResult, useRead } from './requests';

export default function DownloadManagement({ root, canWrite }: { root: string; canWrite: boolean }) {
  const notify = useOperationToast();
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const downloads = useRead(root, `/v2/video-generation/downloads?limit=40&offset=${offset}`, revision, decodeDownloads);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [result, setResult] = useState<ExportResult>();
  const [busy, setBusy] = useState(false);
  const exporting = useRef(false);
  const requestId = useRef(crypto.randomUUID());
  const rows = useMemo(() => downloads.data?.items ?? [], [downloads.data]);
  const eligible = useMemo(() => rows.filter((item) => item.downloadEligible), [rows]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: selected 变化时要换新的 requestId 并清掉上一次导出结果，函数体内不引用它
  useEffect(() => {
    requestId.current = crypto.randomUUID();
    setResult(undefined);
  }, [selected]);

  useEffect(() => {
    if (!downloads.data) return;
    const available = new Set(eligible.map((item) => item.id));
    setSelected((current) => {
      const next = new Set([...current].filter((id) => available.has(id)));
      return next.size === current.size ? current : next;
    });
  }, [downloads.data, eligible]);

  function toggle(id: string, checked: boolean) {
    setSelected((current) => {
      const next = new Set(current);
      if (checked) next.add(id); else next.delete(id);
      return next;
    });
  }

  async function exportZip() {
    if (!canWrite || exporting.current || !selected.size) return;
    exporting.current = true;
    setBusy(true);
    const closePending = notify.pending('正在生成 Drive ZIP', `${selected.size} 个合格视频`);
    try {
      const response = await command<unknown>(root, '/v2/video-generation/downloads/export', 'POST', {
        requestId: requestId.current, deliveryIds: [...selected],
      });
      setResult(decodeExport(response));
      requestId.current = crypto.randomUUID();
      notify.success('ZIP 与校验清单已写入 Google Drive');
    } catch (error) {
      notify.failure('ZIP 导出失败', errorText(error), { uncertain: isUncertainWriteResult(error) });
    } finally {
      closePending();
      exporting.current = false;
      setBusy(false);
    }
  }

  return <div className="ov-stack">
    <ReadToast loading={downloads.loading} title="正在核验 Drive 下载对象" />
    <ReadToast title="Drive 内容读取失败" error={downloads.error} retry={downloads.retry} blocked={downloads.blocked} />
    <section className="ov-card" aria-labelledby="ov-download-title">
      <div className="ov-card-header">
        <h2 id="ov-download-title">Google Drive · 共享云端硬盘</h2>
        <Button variant="ghost" onPress={() => setRevision((value) => value + 1)}>重新核验</Button>
      </div>
      <p className="ov-muted">机器最终通过后登记交付。下载前再次核验 Drive 文件大小、SHA-256、回收站状态和下载权限。</p>
      <div className="ov-download-actions">
        <span role="status">已选 {selected.size} 个文件</span>
        <Button size="sm" variant="secondary" isDisabled={!eligible.length}
          onPress={() => setSelected(new Set(eligible.map((item) => item.id)))}>选择当前页可下载文件</Button>
        <Button size="sm" variant="ghost" isDisabled={!selected.size} onPress={() => setSelected(new Set())}>清空</Button>
        <Button isPending={busy} isDisabled={!canWrite || busy || !selected.size} onPress={() => void exportZip()}>导出 ZIP（{selected.size}）</Button>
      </div>
      {!canWrite && <p role="status">当前为只读权限，可下载单文件，不能创建 ZIP 导出。</p>}
      {downloads.data && !rows.length && <p className="ov-empty">暂无可展示的 Drive 交付记录。</p>}
      {rows.length > 0 && <div className="ov-download-grid">{rows.map((item) => <article key={item.id} className={!item.downloadEligible ? 'is-unavailable' : ''}>
        <div className="ov-download-title">
          <input type="checkbox" aria-label={`选择 ${item.name}`} checked={selected.has(item.id)} disabled={!item.downloadEligible}
            onChange={(event) => toggle(item.id, event.target.checked)} />
          <h3>{item.name}</h3>
          <Chip size="sm">{item.downloadEligible ? '可下载' : '暂不可下载'}</Chip>
        </div>
        <dl>
          <div><dt>内容</dt><dd>{item.kind === 'repaired' ? '修复副本' : '原片'}</dd></div>
          <div><dt>大小</dt><dd>{item.sizeBytes === null ? '—' : displayBytes(item.sizeBytes)}</dd></div>
          <div><dt>Drive file ID</dt><dd className="ov-mono ov-break">{item.driveFileId ?? '—'}</dd></div>
          <div><dt>SHA-256</dt><dd className="ov-mono ov-break">{item.sha256 || '—'}</dd></div>
        </dl>
        {item.reason && <p className="ov-danger">{item.reason}</p>}
        <div className="ov-icon-actions">
          {item.downloadEligible && <a className="ov-link" href={`${root}/v2/video-generation/downloads/${encodeURIComponent(item.id)}/content`} download>下载</a>}
          {item.webViewLink && <a className="ov-link" href={item.webViewLink} target="_blank" rel="noreferrer">在 Drive 中打开</a>}
        </div>
      </article>)}</div>}
      <div className="ov-pagination">
        <span>共 {downloads.data?.total ?? 0} 条交付记录</span>
        <Button size="sm" variant="ghost" isDisabled={!offset || downloads.loading} onPress={() => setOffset((value) => Math.max(0, value - 40))}>上一页</Button>
        <Button size="sm" variant="ghost" isDisabled={offset + 40 >= (downloads.data?.total ?? 0) || downloads.loading} onPress={() => setOffset((value) => value + 40)}>下一页</Button>
      </div>
    </section>

    {result && <section className="ov-card ov-export-result" aria-label="ZIP 导出结果">
      <h2>ZIP 导出结果</h2>
      <p>导出请求 {result.id} · {result.state}</p>
      <div className="ov-resource-grid">
        <article><h3>视频 ZIP</h3><p className="ov-mono ov-break">{result.zip.fileId}</p><p className="ov-mono ov-break">SHA-256 {result.zip.sha256}</p>
          {result.zip.webViewLink && <a className="ov-link" href={result.zip.webViewLink} target="_blank" rel="noreferrer">打开 ZIP</a>}</article>
        <article><h3>校验清单</h3><p className="ov-mono ov-break">{result.manifest.fileId}</p><p className="ov-mono ov-break">SHA-256 {result.manifest.sha256}</p>
          {result.manifest.webViewLink && <a className="ov-link" href={result.manifest.webViewLink} target="_blank" rel="noreferrer">打开清单</a>}</article>
      </div>
    </section>}
  </div>;
}

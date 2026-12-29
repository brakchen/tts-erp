import { Button, Checkbox, Chip, Input, Label, TextField } from '@heroui/react';
import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { ApiError, requestJson } from '../../shared/api/client';
import type { PageProps } from '../../shared/contracts';
import { useOperationToast } from '../../shared/operation-toast';
import { ReadToast, useLoadingToast } from '../../shared/read-toast';
import { decodeSearchResponse, type SearchItem, type SearchResponse } from './contracts';
import './video-search.css';

function errorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) return '检索失败，请重试';
  if (error.status === 404) return '未找到该作品或所属数据集';
  if (error.status === 409) return '快照已变化，请重新检索';
  if (error.status === 422) return '作品号或确认项不符合要求，请核对首屏前 20 条';
  if (error.status === 403) return '当前账号没有同款检索权限';
  if (error.status === 429) return '请求过于频繁，请稍后重试';
  return '检索服务暂时不可用，请重试';
}

function ResultCard({ item, confirmed, onConfirm, onCopy }: {
  item: SearchItem;
  confirmed: boolean;
  onConfirm?: () => void;
  onCopy: (id: string) => void;
}) {
  return <li className="video-result-card">
    <div className="video-result-heading">
      <span className="video-rank">#{item.rank}</span>
      {item.replacedByFeedback && <Chip size="sm" className="video-feedback-chip"><Chip.Label>反馈补入</Chip.Label></Chip>}
    </div>
    <div className="video-aweme" title={item.awemeId}>{item.awemeId}</div>
    <div className="video-result-meta">种子余弦 {item.similarity.toFixed(4)}</div>
    <div className="video-result-actions">
      {item.confirmedAllowed && <Checkbox aria-label={`确认作品 ${item.awemeId}`} isSelected={confirmed} onChange={onConfirm}>
        <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
      </Checkbox>}
      <Button size="sm" variant="ghost" aria-label={`复制作品号 ${item.awemeId}`} onPress={() => onCopy(item.awemeId)}>复制作品号</Button>
    </div>
  </li>;
}

export default function VideoSearch({ bootstrap }: PageProps) {
  const root = bootstrap.rootPath;
  const notify = useOperationToast();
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
    activeRequest.current?.abort();
  }, []);
  useLoadingToast(loading, '正在检索视频');
  useLoadingToast(applying, '正在应用确认并重排');

  const current = useMemo(() => mode === 'base' ? base : ranked ?? base, [mode, base, ranked]);
  const firstTwenty = useMemo(() => base?.items.filter((item) => item.confirmedAllowed) ?? [], [base]);

  function startSearch(event?: FormEvent) {
    event?.preventDefault();
    const id = awemeId.trim();
    if (!/^\d+$/.test(id)) {
      notify.warning('请输入纯数字作品号');
      return;
    }
    const sequence = ++requestId.current;
    activeRequest.current?.abort();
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
    }, decodeSearchResponse)
      .then(({ data }) => {
        if (sequence !== requestId.current) return;
        setRanked(data);
        setMode('frozen');
      })
      .catch((failure) => {
        if (sequence === requestId.current) setError(errorMessage(failure));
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

  async function copy(id: string) {
    try {
      await navigator.clipboard.writeText(id);
      notify.success('作品号已复制', id);
    } catch {
      notify.failure('复制失败，请手动选择作品号');
    }
  }

  const hasConfirmation = confirmed.size > 0;
  const canConfirm = Boolean(base && firstTwenty.length && !applying && !loading);
  return <div className="erp-page video-search-page">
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
    {!base && !loading && !error && <section className="video-search-intro" aria-label="检索步骤">
      <h2>从一条已知同款继续找素材</h2>
      <ol><li>输入作品号，先看同博主原排序前 20 条。</li><li>勾选明确同款，保持当前快照。</li><li>用冻结模型生成 100 条，比较新增画面。</li></ol>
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
        <div className="video-mode-actions" role="group" aria-label="排序方式">
          <Button variant={mode === 'base' ? 'primary' : 'secondary'} aria-pressed={mode === 'base'} onPress={() => setMode('base')}>原排序</Button>
          <Button variant={mode === 'frozen' ? 'primary' : 'secondary'} aria-pressed={mode === 'frozen'} onPress={() => setMode('frozen')}>冻结版 {base.rankerVersion}</Button>
        </div>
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
        {current?.items.map((item) => <ResultCard key={item.awemeId} item={item}
          confirmed={confirmed.has(item.awemeId)} onConfirm={() => toggleConfirmation(item.awemeId)} onCopy={copy} />)}
      </ol>
    </section>}
  </div>;
}

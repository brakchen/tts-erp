import { useMemo } from 'react';
import { Button, Disclosure, Input, Label, TextField } from '@heroui/react';
import { diffLines } from 'diff';
import type { Review } from './contracts';
import { NoticeToast } from '../../shared/notice-toast';

/** jsdiff 9.0.0, BSD-3-Clause: https://github.com/kpdecker/jsdiff.
 * Display-only text differences. Eligibility is Review.hasChanges from the server.
 */
export default function PublishReview({ review, comment, disabled, changeComment, back, publish }: {
  review: Review; comment: string; disabled: boolean; changeComment: (value: string) => void; back: () => void; publish: () => void;
}) {
  const changes = useMemo(() => diffLines(review.publishedText ?? '', review.candidateText, { timeout: 100, maxEditLength: 5000 }), [review]);
  return <section aria-label="发布检查" className="erp-panel runtime-config-workspace space-y-4 min-w-0">
    <h2 className="text-xl font-semibold">检查本次修改</h2>
    <p>{review.publishedVersion === null ? '首次发布' : `当前发布 v${review.publishedVersion}`} · 检查没有保存或发布任何内容。</p>
    <NoticeToast source="runtime-no-changes" title={!review.hasChanges ? '与当前发布内容一致，无需重复发布。' : ''} tone="warning" timeout={0} />
    <section aria-label="内容变更" className="min-w-0">
      <h3 className="font-semibold">本次内容变更</h3>
      {changes ? <section className="rounded-lg bg-default p-3 text-sm" aria-label="增加和删除的内容">{changes.map((change, index) => {
        const key = `diff-${changes.slice(0, index).reduce((total, item) => total + item.value.length, 0)}`;
        const lines = change.value.split('\n').length;
        const content = <pre key={key} className={`runtime-config-diff ${change.added ? 'text-emerald-800 dark:text-emerald-300' : change.removed ? 'text-red-800 dark:text-red-300' : ''}`}>{change.added ? '＋ 新增\n' : change.removed ? '− 删除\n' : '  未变\n'}{change.value}</pre>;
        return !change.added && !change.removed && lines > 8 ? <details key={key}><summary>展开未变内容（{lines} 行）</summary>{content}</details> : <div key={key}>{content}</div>;
      })}</section> : <p>差异过大，未生成高亮；请检查下方完整内容。</p>}
    </section>
    <Disclosure><Disclosure.Heading><Disclosure.Trigger type="button" className="inline-flex items-center gap-2 text-left">查看当前生效内容和准备发布的完整内容<Disclosure.Indicator /></Disclosure.Trigger></Disclosure.Heading><Disclosure.Content><Disclosure.Body className="grid min-w-0 gap-4 lg:grid-cols-2">
      <section className="min-w-0"><h3 className="font-semibold">当前生效内容</h3><pre className="whitespace-pre-wrap break-all">{review.publishedText ?? '尚未发布'}</pre></section>
      <section className="min-w-0"><h3 className="font-semibold">准备发布的内容</h3><pre className="whitespace-pre-wrap break-all">{review.candidateText}</pre></section>
    </Disclosure.Body></Disclosure.Content></Disclosure>
    <TextField value={comment} isDisabled={disabled} onChange={changeComment}><Label>发布说明</Label><Input maxLength={2000} placeholder="选填：说明本次修改的目的" /></TextField>
    <p>确认后将保存本次内容并发布新版本。后续读取将使用此版本，正在运行的任务不会因此自动重新执行。</p>
    <div className="runtime-config-actions"><Button variant="secondary" isDisabled={disabled} onPress={back}>返回修改</Button><Button isDisabled={disabled || !review.hasChanges} onPress={publish}>确认发布</Button></div>
  </section>;
}

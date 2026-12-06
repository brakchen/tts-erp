import { Alert, Button } from '@heroui/react';
import type { Batch, Counts, Hold } from './contracts';

export function ReadError({ name, error }: { name: string; error?: string }) {
  return error && <Alert status="danger"><Alert.Content><Alert.Title>{name}暂不可用</Alert.Title><Alert.Description>{error}</Alert.Description></Alert.Content></Alert>;
}
export function Facts({ items }: { items: [string, string | number | null | undefined][] }) {
  return <dl className="grid min-w-0 gap-x-6 gap-y-2 sm:grid-cols-2">{items.map(([label, value]) => <div key={label} className="min-w-0"><dt className="text-sm text-muted">{label}</dt><dd className="break-words">{value ?? '—'}</dd></div>)}</dl>;
}
const countLabels: [keyof Counts, string][] = [
  ['planned', '计划视频'], ['submitted', '已提交'], ['submittedUnconfirmed', '提交待确认'],
  ['publishedVerified', '平台已确认'], ['linkedVerified', '挂链已确认'], ['failedUnsubmitted', '未提交失败'],
  ['blocked', '受阻'], ['unknown', '结果未知'], ['musicExceptions', '音乐异常'], ['musicUnknown', '音乐待确认'],
];
export function CountFacts({ counts }: { counts: Counts }) {
  return <dl aria-label="服务端批次统计" className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">{countLabels.map(([key, label]) => <div key={key} className="rounded-lg border border-default p-3"><dt className="text-sm text-muted">{label}</dt><dd className="mt-1 text-2xl font-semibold tabular-nums">{counts[key]}</dd></div>)}</dl>;
}
export function BatchFacts({ batch }: { batch: Batch }) {
  return <div className="space-y-4"><Facts items={[
    ['业务日期', `${batch.businessDate} · ${batch.timezone}`], ['店铺', batch.storeLabels.join('、')],
    ['批次状态', batch.statusLabel], ['当前进展', batch.stageLabel], ['设备收尾', batch.closeout.label],
    ['下一步时间', batch.nextActionAt], ['最近更新', batch.updatedAt],
  ]} /><CountFacts counts={batch.counts} /><p className="text-sm text-muted">已提交表示进行过提交尝试；平台确认、商品挂链和音乐结果分别记录。</p>
    <details><summary>批次记录</summary><Facts items={[
      ['批次编号', batch.batchId], ['规则版本', batch.policyVersion], ['计划版本', batch.planRevision],
    ]} /></details></div>;
}
export function Pagination({ name, hasPrevious, hasNext, loading, blocked, previous, next }: {
  name: string; hasPrevious: boolean; hasNext: boolean; loading: boolean; blocked: boolean; previous: () => void; next: () => void;
}) {
  return <nav aria-label={`${name}分页`} className="flex flex-wrap gap-2"><Button variant="secondary" size="sm" isDisabled={!hasPrevious || loading || blocked} onPress={previous}>上一页</Button><Button variant="secondary" size="sm" isDisabled={!hasNext || loading || blocked} onPress={next}>下一页</Button></nav>;
}
export function HoldCard({ hold, disabled, onAction, onDetail, onControl }: {
  hold: Hold; disabled: boolean; onAction: (hold: Hold, action: 'ack' | 'request_recheck') => void; onDetail: (hold: Hold) => void; onControl?: (hold: Hold) => void;
}) {
  return <article aria-label={`${hold.deviceLabel}人工待办`} className="space-y-3 rounded-lg border border-warning p-4">
    <div className="flex flex-wrap items-center justify-between gap-2"><h3 className="font-semibold">{hold.deviceLabel} · {hold.statusLabel}</h3><span className="text-sm">{hold.deviceSerialMasked}</span></div>
    <p>{hold.reasonLabel}</p><Facts items={[
      ['设备', hold.deviceSerialMasked], ['发现时间', hold.detectedAt], ['接手时间', hold.acknowledgedAt],
      ['请求检查时间', hold.recheckRequestedAt], ['执行者最近在线', hold.lastExecutorSeenAt],
      ['通知状态', hold.notification.statusLabel], ['通知最近尝试', hold.notification.lastAttemptAt],
      ['通知下次尝试', hold.notification.nextAttemptAt], ['通知最近接收', hold.notification.lastSuccessAt],
    ]} />
    <p className="text-sm">请在手机上处理验证码。“我来处理”仅登记接手；完成后点击“已处理，请检查”，系统检查通过前设备仍保持等待。通知已接受不代表已读或验证码已解除。</p>
    <div className="flex flex-wrap gap-2">
      {hold.allowedActions.includes('ack') && <Button variant="secondary" isDisabled={disabled} onPress={() => onAction(hold, 'ack')}>我来处理</Button>}
      {hold.allowedActions.includes('request_recheck') && <Button isDisabled={disabled} onPress={() => onAction(hold, 'request_recheck')}>已处理，请检查</Button>}
      {onControl && <Button variant="secondary" isDisabled={disabled} onPress={() => onControl(hold)}>远程操控</Button>}
      <Button variant="tertiary" onPress={() => onDetail(hold)}>查看待办详情</Button>
    </div>
  </article>;
}

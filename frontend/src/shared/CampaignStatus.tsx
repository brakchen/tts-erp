import { Chip } from '@heroui/react';
import type { CampaignStatus } from './campaign-status';

export const campaignStatusNote = '计划状态每 10 分钟同步一次，与所选消耗日期无关。页面显示最近读取的状态，可刷新获取最新结果。';

export function CampaignStatusBadge({ status }: { status: CampaignStatus | null }) {
  if (!status) return <span>尚未同步</span>;
  const color = status.isStale ? 'default' : status.code === 'active' ? 'success' : status.code === 'not_delivering' ? 'warning' : 'default';
  return <div className="min-w-28 space-y-1">
    <Chip size="sm" color={color} variant="soft" className="whitespace-nowrap">{status.isStale ? `上次：${status.label}` : status.label}</Chip>
    {status.detail && <p className="text-xs break-words">{status.detail}</p>}
    {status.isStale && <p className="text-xs text-warning">状态更新滞后</p>}
  </div>;
}

export function CampaignStatusTime({ status }: { status: CampaignStatus | null }) {
  if (!status) return <span>—</span>;
  // Presentation only: preserve the source instant and show the browser's timezone explicitly.
  const displayTime = new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
    second: '2-digit', hourCycle: 'h23', timeZoneName: 'short',
  }).format(new Date(status.observedAt));
  return <time className="whitespace-nowrap" dateTime={status.observedAt} title={`状态采集时间：${status.observedAt}`}>{displayTime}</time>;
}

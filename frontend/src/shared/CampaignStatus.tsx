import { Chip } from '@heroui/react';
import type { CampaignStatus } from './campaign-status';
import { formatReportingTimestamp, REPORTING_TIME_LABEL } from './reporting-time';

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
  const displayTime = formatReportingTimestamp(status.observedAt);
  return <time className="whitespace-nowrap" dateTime={status.observedAt} title={`状态采集时间 · ${REPORTING_TIME_LABEL} · ${displayTime}`}>{displayTime}</time>;
}

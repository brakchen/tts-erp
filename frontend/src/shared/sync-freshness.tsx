import { useEffect, useRef, useState } from 'react';
import { Button, Popover } from '@heroui/react';
import { useRealtimeRead } from './realtime';
import { formatSyncTime } from './reporting-time';
import './sync-freshness.css';

interface ShopSummary {
  healthy: number;
  badge: string;
  thresholdMinutes: number;
  shops: { id: string; name: string; syncedAt: string | null; severity: string }[];
}

interface FreshnessSource {
  summary?: ShopSummary;
  key: string;
  label: string;
  synced_at: string | null;
  severity: string;
  last_status: string | null;
  detail: string | null;
}

interface FreshnessOverview {
  server_time: string;
  sources: FreshnessSource[];
}

function object(value: unknown): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) invalid();
  return value as Record<string, unknown>;
}

function array<T>(value: unknown, item: (entry: unknown) => T): T[] {
  if (!Array.isArray(value)) invalid();
  return value.map(item);
}

function text(value: unknown): string {
  if (typeof value !== 'string') invalid();
  return value;
}

function nullableText(value: unknown): string | null {
  if (value === null) return null;
  return text(value);
}

function invalid(): never {
  throw new Error('数据格式不符合约定');
}

function decodeSummary(value: unknown): ShopSummary | undefined {
  if (value == null) return undefined;
  const summary = object(value);
  if (typeof summary.healthy !== 'number' || typeof summary.threshold_minutes !== 'number') invalid();
  return {
    healthy: summary.healthy,
    badge: text(summary.badge),
    thresholdMinutes: summary.threshold_minutes,
    shops: array(summary.shops, entry => {
      const shop = object(entry);
      return { id: text(shop.shop_id), name: text(shop.name), syncedAt: nullableText(shop.synced_at), severity: text(shop.severity) };
    }),
  };
}

function decodeFreshnessOverview(value: unknown): FreshnessOverview {
  const row = object(value);
  return {
    server_time: text(row.server_time),
    sources: array(row.sources, (entry) => {
      const source = object(entry);
      return {
        key: text(source.key),
        summary: decodeSummary(source.shop_summary),
        label: text(source.label),
        synced_at: nullableText(source.synced_at),
        severity: text(source.severity),
        last_status: nullableText(source.last_status),
        detail: nullableText(source.detail),
      };
    }),
  };
}

function severityMeta(severity: string): { color: 'success' | 'danger'; text: string } {
  return severity === 'ok'
    ? { color: 'success', text: '正常' }
    : { color: 'danger', text: '滞后' };
}

const shopStates: Record<string, string> = { ok: '正常', crit: '超时', unknown: '暂无数据' };
const badgeColors: Record<string, string> = { ok: 'success', warn: 'warning', crit: 'danger', unknown: 'neutral' };

function ShopIndicator({ source, summary }: { source: FreshnessSource; summary: ShopSummary }) {
  const [mode, setMode] = useState<'hover' | 'press' | null>(null);
  const closeTimer = useRef<number | undefined>(undefined);
  const cancelClose = () => window.clearTimeout(closeTimer.current);
  useEffect(() => () => window.clearTimeout(closeTimer.current), []);
  useEffect(() => {
    if (mode !== 'hover') return;
    function dismiss(event: KeyboardEvent) {
      if (event.key === 'Escape') setMode(null);
    }
    document.addEventListener('keydown', dismiss);
    return () => document.removeEventListener('keydown', dismiss);
  }, [mode]);
  function preview() {
    cancelClose();
    setMode(current => current ?? 'hover');
  }
  function leave() {
    cancelClose();
    // Allow the pointer to cross the gap into the portalled panel.
    closeTimer.current = window.setTimeout(() => {
      setMode(current => current === 'hover' ? null : current);
    }, 150);
  }
  // A hover preview must leave focus in the current page input.
  const Panel = mode === 'hover' ? 'div' : Popover.Dialog;
  const minutes = summary.thresholdMinutes;
  const threshold = minutes % 60 ? `${minutes} 分钟` : `${minutes / 60} 小时`;
  return <div className="erp-sync-anchor" onMouseEnter={preview} onMouseLeave={leave}>
    <Popover isOpen={mode !== null} onOpenChange={open => setMode(open ? 'press' : null)}>
      <Button variant="ghost" size="sm" className="erp-sync-freshness-item" data-source={source.key} data-severity={source.severity}>
        <span className="erp-sync-freshness-chip" data-color={badgeColors[source.severity]}>{summary.badge}</span>
        <span className="erp-sync-freshness-label">{source.label}</span>
        <time dateTime={source.synced_at ?? undefined}>{formatSyncTime(source.synced_at).label}</time>
      </Button>
      <Popover.Content isNonModal placement="bottom" offset={0} className="erp-sync-bridge">
        <Panel className="erp-sync-body" onMouseEnter={cancelClose} onMouseLeave={leave} aria-label={source.label + '同步情况'}>
          <section className="erp-sync-panel" aria-label={source.label + '同步情况'}>
            <header><strong>{source.label}同步情况</strong><span>{summary.healthy}/{summary.shops.length} 正常</span></header>
            <div className="erp-sync-list" tabIndex={0}>
              <table><thead><tr><th>店铺</th><th>最近同步时间</th><th>状态</th></tr></thead>
                <tbody>{summary.shops.map(shop => {
                  const time = formatSyncTime(shop.syncedAt);
                  return <tr key={shop.id}>
                    <td title={shop.id}>{shop.name}</td>
                    <td><time dateTime={shop.syncedAt ?? undefined} title={time.title}>{time.label}</time></td>
                    <td><span className="erp-sync-freshness-chip" data-color={badgeColors[shop.severity]}>{shopStates[shop.severity]}</span></td>
                  </tr>;
                })}</tbody>
              </table>
              {!summary.shops.length && <p>暂无可查看的店铺</p>}
            </div>
            <small>越南时间（UTC+7） · 超过 {threshold} 未同步视为超时</small>
          </section>
        </Panel>
      </Popover.Content>
    </Popover>
  </div>;
}

/** Global header strip for the data sync progress: one chip per source, no
 * section title. Reads the same overview endpoint the cockpit card used. */
export function SyncFreshness({ root }: { root: string }) {
  const freshness = useRealtimeRead({ root, path: '/v2/sync/freshness-overview', decode: decodeFreshnessOverview });
  if (freshness.error && !freshness.data) return <div className="erp-sync-freshness"><span className="erp-sync-freshness-failed">同步状态加载失败</span></div>;
  if (!freshness.data) return null;
  return <div className="erp-sync-freshness">
    {freshness.data.sources.map((source) => {
      if (source.summary) return <ShopIndicator key={source.key} source={source} summary={source.summary} />;
      const severity = severityMeta(source.severity);
      const syncTime = formatSyncTime(source.synced_at);
      return <span key={source.key} className="erp-sync-freshness-item" data-source={source.key} data-severity={source.severity}>
        <span className="erp-sync-freshness-chip" data-color={severity.color}>{severity.text}</span>
        <span className="erp-sync-freshness-label">{source.label}</span>
        <time dateTime={source.synced_at ?? undefined} title={syncTime.title}>{syncTime.label}</time>
      </span>;
    })}
  </div>;
}

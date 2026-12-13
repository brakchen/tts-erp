import { useRealtimeRead } from './realtime';
import { formatSyncTime } from './reporting-time';
import './sync-freshness.css';

interface FreshnessSource {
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

function decodeFreshnessOverview(value: unknown): FreshnessOverview {
  const row = object(value);
  return {
    server_time: text(row.server_time),
    sources: array(row.sources, (entry) => {
      const source = object(entry);
      return {
        key: text(source.key),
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

/** Global header strip for the data sync progress: one chip per source, no
 * section title. Reads the same overview endpoint the cockpit card used. */
export function SyncFreshness({ root }: { root: string }) {
  const freshness = useRealtimeRead({ root, path: '/v2/sync/freshness-overview', decode: decodeFreshnessOverview });
  if (freshness.error && !freshness.data) return <div className="erp-sync-freshness"><span className="erp-sync-freshness-failed">同步状态加载失败</span></div>;
  if (!freshness.data) return null;
  return <div className="erp-sync-freshness">
    {freshness.data.sources.map((source) => {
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

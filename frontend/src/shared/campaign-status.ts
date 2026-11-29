/** Current campaign observations are classified by the server, independently of spend dates. */
export interface CampaignStatus {
  code: string;
  label: string;
  detail: string | null;
  observedAt: string;
  receivedAt: string;
  isStale: boolean;
  rawPrimaryStatus: string | null;
  rawStatus: string | null;
  rawOptStatus: string | null;
}

function invalid(): never { throw new Error('数据格式不符合约定'); }
function string(value: unknown): string { return typeof value === 'string' ? value : invalid(); }
function nullableString(value: unknown): string | null { return value === null ? null : string(value); }
function timestamp(value: unknown): string {
  const result = string(value);
  if (!/T.*(?:Z|[+-]\d{2}:\d{2})$/.test(result) || Number.isNaN(Date.parse(result))) invalid();
  return result;
}

export function decodeCampaignStatus(value: unknown): CampaignStatus | null {
  // Older rows and responses can lack an observation; never infer a delivery state.
  if (value == null) return null;
  if (typeof value !== 'object' || Array.isArray(value)) invalid();
  const r = value as Record<string, unknown>;
  if (typeof r.isStale !== 'boolean') invalid();
  return {
    code: string(r.code), label: string(r.label), detail: nullableString(r.detail),
    observedAt: timestamp(r.observedAt), receivedAt: timestamp(r.receivedAt), isStale: r.isStale,
    rawPrimaryStatus: nullableString(r.rawPrimaryStatus), rawStatus: nullableString(r.rawStatus),
    rawOptStatus: nullableString(r.rawOptStatus),
  };
}

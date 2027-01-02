// Media library wire fields are camelCase. State, size caps and eligibility
// belong to the API; the browser only renders what the server returned.
export type Count = number | string;

export interface Asset {
  assetId: string;
  kind: string;
  filename: string;
  contentType: string;
  sizeBytes: Count;
  description: string | null;
  tags: string[];
  status: string;
  failureReason: string | null;
  uploadedAt: string | null;
  uploadedByPrefix: string | null;
  createdAt: string;
  url: string | null;
  urlExpiresAt: string | null;
  captionUrl: string | null;
  captionLanguage: string | null;
  /** Server-generated cover for videos; absent or null falls back to client capture. */
  coverUrl?: string | null;
  coverUrlExpiresAt?: string | null;
  durationSeconds?: number | null;
  width?: number | null;
  height?: number | null;
  usedByPacks?: PackReference[] | null;
}

export interface PackReference {
  packId: string;
  name: string;
  position?: number;
}

export interface MediaPack extends PackReference {
  videoCount: Count;
  category: string;
  templateNumber: number;
}

export interface PackVideo {
  position: number;
  asset: Asset;
}

export interface PackVideoList {
  items: PackVideo[];
  total: Count;
}

export interface FeedPage<T> {
  items: T[];
  total: Count;
  nextCursor: string | null;
}

export interface AssetList extends FeedPage<Asset> {
  limit: Count;
  offset: Count;
}

export interface UploadTicket {
  assetId: string;
  objectKey: string;
  uploadUrl: string;
  uploadExpiresAt: string;
  requiredHeaders: Record<string, string>;
}

function invalid(): never {
  throw new Error('媒体资产响应格式错误');
}
function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return invalid();
  return value as Record<string, unknown>;
}
function text(value: unknown): string {
  return typeof value === 'string' ? value : invalid();
}
function nullableText(value: unknown): string | null {
  return value === null || value === undefined ? null : text(value);
}
function count(value: unknown): Count {
  return (typeof value === 'number' && Number.isSafeInteger(value) && value >= 0)
    || (typeof value === 'string' && /^(0|[1-9]\d*)$/.test(value))
    ? value
    : invalid();
}
function identity(value: unknown): string {
  if (typeof value === 'number' && Number.isSafeInteger(value) && value > 0) return String(value);
  if (typeof value === 'string' && /^[1-9]\d*$/.test(value)) return value;
  return invalid();
}
function tags(value: unknown): string[] {
  if (!Array.isArray(value)) return invalid();
  return value.map((item) => text(item));
}
function optionalUrl(value: unknown): string | null {
  return typeof value === 'string' && value ? value : null;
}
function optionalSeconds(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
}
function optionalPixels(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0 ? value : null;
}

function decodePackReference(value: unknown): PackReference {
  const row = object(value);
  if (row.position !== undefined && row.position !== null
    && (typeof row.position !== 'number' || !Number.isSafeInteger(row.position) || row.position < 1)) return invalid();
  return {
    packId: identity(row.packId),
    name: text(row.name),
    ...(typeof row.position === 'number' && { position: row.position }),
  };
}

export function decodeMediaPack(value: unknown): MediaPack {
  const row = object(value);
  const name = text(row.name);
  const category = row.category === undefined ? name.split(' / ', 1)[0].trim() : text(row.category);
  const fallback = Number(/模板([0-9]+)/.exec(name)?.[1] ?? 0);
  const templateNumber = row.templateNumber === undefined ? fallback : row.templateNumber;
  if (typeof templateNumber !== 'number' || !Number.isSafeInteger(templateNumber) || templateNumber < 0) return invalid();
  return { ...decodePackReference(row), videoCount: count(row.videoCount), category, templateNumber };
}

export function decodeMediaPackFeed(value: unknown): FeedPage<MediaPack> {
  const row = object(value);
  if (!Array.isArray(row.items)) return invalid();
  return { items: row.items.map(decodeMediaPack), total: count(row.total), nextCursor: nullableText(row.nextCursor) };
}

export function decodePackVideos(value: unknown): PackVideoList {
  const row = object(value);
  if (!Array.isArray(row.items)) return invalid();
  return {
    items: row.items.map((entry) => {
      const item = object(entry);
      if (typeof item.position !== 'number' || !Number.isSafeInteger(item.position) || item.position < 1) return invalid();
      return { position: item.position, asset: decodeAsset(item.asset) };
    }),
    total: count(row.total),
  };
}

export function decodeAsset(value: unknown): Asset {
  const row = object(value);
  if (row.usedByPacks !== undefined && row.usedByPacks !== null && !Array.isArray(row.usedByPacks)) return invalid();
  return {
    assetId: identity(row.asset_id),
    kind: text(row.kind),
    filename: text(row.filename),
    contentType: text(row.content_type),
    sizeBytes: count(row.size_bytes),
    description: nullableText(row.description),
    tags: tags(row.tags),
    status: text(row.status),
    failureReason: nullableText(row.failure_reason),
    uploadedAt: nullableText(row.uploaded_at),
    uploadedByPrefix: nullableText(row.uploaded_by_prefix),
    createdAt: text(row.created_at),
    url: nullableText(row.url),
    urlExpiresAt: nullableText(row.url_expires_at),
    captionUrl: nullableText(row.captionUrl),
    captionLanguage: nullableText(row.captionLanguage),
    coverUrl: optionalUrl(row.cover_url),
    coverUrlExpiresAt: optionalUrl(row.cover_url_expires_at),
    durationSeconds: optionalSeconds(row.duration_seconds),
    width: optionalPixels(row.width),
    height: optionalPixels(row.height),
    ...(row.usedByPacks !== undefined && {
      usedByPacks: row.usedByPacks === null ? null : row.usedByPacks.map(decodePackReference),
    }),
  };
}

export function decodeTags(value: unknown): string[] {
  return tags(value);
}

export function decodeAssetList(value: unknown): AssetList {
  const row = object(value);
  if (!Array.isArray(row.items)) return invalid();
  return {
    items: row.items.map(decodeAsset),
    total: count(row.total),
    limit: count(row.limit),
    offset: count(row.offset),
    nextCursor: nullableText(row.nextCursor),
  };
}

export function decodeUploadConfirmation(value: unknown, expectedAssetId: string): Count {
  const row = object(value);
  if (identity(row.asset_id) !== expectedAssetId || row.status !== 'ready') return invalid();
  return count(row.size_bytes);
}

export function decodeUploadTicket(value: unknown): UploadTicket {
  const row = object(value);
  const headers = object(row.required_headers);
  const parsed = new URL(text(row.upload_url));
  if (!['https:', 'http:'].includes(parsed.protocol) || parsed.username || parsed.password) {
    return invalid();
  }
  return {
    assetId: identity(row.asset_id),
    objectKey: text(row.object_key),
    uploadUrl: text(row.upload_url),
    uploadExpiresAt: text(row.upload_expires_at),
    requiredHeaders: Object.fromEntries(
      Object.entries(headers).map(([key, item]) => [key, text(item)]),
    ),
  };
}

/** Display-only byte formatting. It never feeds a business decision. */
export function displayBytes(value: Count): string {
  const bytes = Number(value);
  if (!Number.isFinite(bytes) || bytes < 0) return '—';
  if (bytes < 1024) return `${bytes} B`;
  const units = ['KiB', 'MiB', 'GiB'];
  let scaled = bytes / 1024;
  let index = 0;
  while (scaled >= 1024 && index < units.length - 1) {
    scaled /= 1024;
    index += 1;
  }
  return `${scaled.toFixed(scaled >= 10 ? 0 : 1)} ${units[index]}`;
}

/** Display-only time formatting; an unknown or invalid time renders a placeholder. */
export function displayUploadedAt(value: string | null | undefined): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  const pad = (part: number) => String(part).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** Display-only duration: whole seconds as m:ss, unknown stays a placeholder. */
export function displayDuration(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return '—';
  const seconds = Math.round(value);
  const minutes = Math.floor(seconds / 60);
  return `${minutes}:${String(seconds % 60).padStart(2, '0')}`;
}

/** Display-only frame size; only complete integer pairs are shown. */
export function displayDimensions(asset: Pick<Asset, 'width' | 'height'>): string {
  const { width, height } = asset;
  if (typeof width !== 'number' || typeof height !== 'number') return '—';
  if (!Number.isSafeInteger(width) || !Number.isSafeInteger(height) || width < 1 || height < 1) return '—';
  return `${width} × ${height}`;
}

export const assetKinds = [
  { value: '', label: '全部类型' },
  { value: 'image', label: '图片' },
  { value: 'video', label: '视频' },
] as const;

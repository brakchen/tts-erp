export interface SearchItem {
  rank: number;
  awemeId: string;
  videoPk: number;
  author?: string;
  similarity: number;
  confirmedAllowed: boolean;
  replacedByFeedback: boolean;
}

export interface UploadSearchResponse {
  datasetId: string;
  mediaKind: 'video' | 'image';
  throughPk: number;
  totalWorks: number;
  distinctFiles: number;
  candidateCount: number;
  driveIndexUrl: string;
  items: SearchItem[];
}

export interface DriveLinkResponse {
  awemeId: string;
  driveUrl: string;
  permissionCreated: boolean;
}

export interface SearchResponse {
  datasetId: string;
  author: string;
  throughPk: number;
  totalWorks: number;
  distinctFiles: number;
  candidateCount: number;
  nearThreshold: number | null;
  rankerVersion: string;
  ranking: string;
  confirmedCount: number;
  driveIndexUrl: string;
  items: SearchItem[];
}

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('检索响应格式错误');
  return value as Record<string, unknown>;
}

function text(value: unknown, field: string): string {
  if (typeof value !== 'string' || !value) throw new Error(`检索响应缺少 ${field}`);
  return value;
}

function integer(value: unknown, field: string): number {
  if (!Number.isSafeInteger(value)) throw new Error(`检索响应缺少 ${field}`);
  return value as number;
}

function bool(value: unknown, field: string): boolean {
  if (typeof value !== 'boolean') throw new Error(`检索响应缺少 ${field}`);
  return value;
}

function item(value: unknown): SearchItem {
  const row = record(value);
  const similarity = row.similarity;
  if (typeof similarity !== 'number' || !Number.isFinite(similarity)) throw new Error('相似度格式错误');
  const author = row.author;
  if (author !== undefined && (typeof author !== 'string' || !author)) throw new Error('博主格式错误');
  return {
    rank: integer(row.rank, 'rank'),
    awemeId: text(row.awemeId, 'awemeId'),
    videoPk: integer(row.videoPk, 'videoPk'),
    author,
    similarity,
    confirmedAllowed: bool(row.confirmedAllowed, 'confirmedAllowed'),
    replacedByFeedback: bool(row.replacedByFeedback, 'replacedByFeedback'),
  };
}

export function decodeUploadSearchResponse(raw: string): UploadSearchResponse {
  const value = record(JSON.parse(raw));
  if (!Array.isArray(value.items)) throw new Error('检索结果格式错误');
  const mediaKind = text(value.mediaKind, 'mediaKind');
  if (mediaKind !== 'video' && mediaKind !== 'image') throw new Error('媒体类型格式错误');
  const driveIndexUrl = text(value.driveIndexUrl, 'driveIndexUrl');
  if (!driveIndexUrl.startsWith('https://')) throw new Error('原片索引格式错误');
  return {
    datasetId: text(value.datasetId, 'datasetId'),
    mediaKind,
    throughPk: integer(value.throughPk, 'throughPk'),
    totalWorks: integer(value.totalWorks, 'totalWorks'),
    distinctFiles: integer(value.distinctFiles, 'distinctFiles'),
    candidateCount: integer(value.candidateCount, 'candidateCount'),
    driveIndexUrl,
    items: value.items.map(item),
  };
}

export function decodeDriveLinkResponse(raw: string): DriveLinkResponse {
  const value = record(JSON.parse(raw));
  const driveUrl = text(value.driveUrl, 'driveUrl');
  if (!driveUrl.startsWith('https://drive.google.com/file/d/')) throw new Error('分享链接格式错误');
  return {
    awemeId: text(value.awemeId, 'awemeId'),
    driveUrl,
    permissionCreated: bool(value.permissionCreated, 'permissionCreated'),
  };
}

export function decodeSearchResponse(raw: string): SearchResponse {
  const value = record(JSON.parse(raw));
  if (!Array.isArray(value.items)) throw new Error('检索结果格式错误');
  const nearThreshold = value.nearThreshold;
  if (nearThreshold !== null && (typeof nearThreshold !== 'number' || !Number.isFinite(nearThreshold))) {
    throw new Error('近似阈值格式错误');
  }
  const driveIndexUrl = text(value.driveIndexUrl, 'driveIndexUrl');
  if (!driveIndexUrl.startsWith('https://')) throw new Error('原片索引格式错误');
  return {
    datasetId: text(value.datasetId, 'datasetId'),
    author: text(value.author, 'author'),
    throughPk: integer(value.throughPk, 'throughPk'),
    totalWorks: integer(value.totalWorks, 'totalWorks'),
    distinctFiles: integer(value.distinctFiles, 'distinctFiles'),
    candidateCount: integer(value.candidateCount, 'candidateCount'),
    nearThreshold,
    rankerVersion: text(value.rankerVersion, 'rankerVersion'),
    ranking: text(value.ranking, 'ranking'),
    confirmedCount: integer(value.confirmedCount, 'confirmedCount'),
    driveIndexUrl,
    items: value.items.map(item),
  };
}

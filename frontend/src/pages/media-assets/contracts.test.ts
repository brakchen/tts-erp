import { describe, expect, it } from 'vitest';
import {
  decodeAsset,
  decodeAssetList,
  decodeUploadTicket,
  decodeTags,
  decodePackVideos,
  decodeMediaPack,
  displayBytes,
  displayDimensions,
  displayDuration,
  displayUploadedAt,
} from './contracts';

function asset(overrides: Record<string, unknown> = {}) {
  return {
    asset_id: 12,
    kind: 'image',
    filename: 'shot.jpg',
    content_type: 'image/jpeg',
    size_bytes: 2048,
    description: null,
    tags: [],
    status: 'ready',
    failure_reason: null,
    uploaded_at: '2026-11-03T10:00:00Z',
    uploaded_by_prefix: 'ttserp_',
    created_at: '2026-11-03T09:00:00Z',
    url: 'http://127.0.0.1:9000/bucket/shot.jpg?sig=1',
    url_expires_at: null,
    ...overrides,
  };
}

describe('media asset wire contracts', () => {
  it('decodes one asset', () => {
    const row = decodeAsset(asset({ captionUrl: 'https://media.test/caption.vtt', captionLanguage: 'zh-CN' }));
    expect(row.captionUrl).toBe('https://media.test/caption.vtt');
    expect(row.captionLanguage).toBe('zh-CN');
    expect(row.assetId).toBe('12');
    expect(row.kind).toBe('image');
    expect(row.sizeBytes).toBe(2048);
    expect(row.tags).toEqual([]);
    expect(row.url).toContain('sig=1');
  });

  it('decodes tag arrays and rejects other payload shapes', () => {
    expect(decodeTags(['TEST_有,标点', 'all'])).toEqual(['TEST_有,标点', 'all']);
    expect(() => decodeTags({ items: [] })).toThrow();
  });

  it('decodes ordered pack videos with lossless asset identities and positions', () => {
    const result = decodePackVideos({
      items: [{ position: 1, asset: asset({ asset_id: '9007199254740993', kind: 'video' }) }],
      total: 1,
    });
    expect(result.items[0]).toMatchObject({ position: 1 });
    expect(result.items[0].asset.assetId).toBe('9007199254740993');
    expect(result.total).toBe(1);
    expect(() => decodePackVideos({ items: [{ position: 0, asset: asset() }], total: 1 })).toThrow();
  });

  it('decodes pack categories and clip source positions with legacy fallbacks', () => {
    const pack = decodeMediaPack({
      packId: 9,
      name: '短袖模板 / 模板10',
      videoCount: 2,
      category: '短袖模板',
      templateNumber: 10,
    });
    expect(pack).toMatchObject({ category: '短袖模板', templateNumber: 10 });
    expect(decodeMediaPack({ packId: 8, name: '舞蹈动作视频模板 / 模板2', videoCount: 1 }))
      .toMatchObject({ category: '舞蹈动作视频模板', templateNumber: 2 });
    const row = decodeAsset(asset({
      usedByPacks: [{ packId: 9, name: '短袖模板 / 模板10', position: 3 }],
    }));
    expect(row.usedByPacks?.[0]).toMatchObject({ packId: '9', position: 3 });
    expect(decodeAsset(asset({ usedByPacks: null })).usedByPacks).toBeNull();
  });

  it('decodes cover and media metadata leniently when the fields are missing', () => {
    const legacy = decodeAsset(asset());
    expect(legacy.coverUrl).toBeNull();
    expect(legacy.coverUrlExpiresAt).toBeNull();
    expect(legacy.durationSeconds).toBeNull();
    expect(legacy.width).toBeNull();
    expect(legacy.height).toBeNull();
    const covered = decodeAsset(asset({
      cover_url: 'http://127.0.0.1:9000/bucket/shot.jpg.cover.jpg?sig=2',
      cover_url_expires_at: '2026-11-03T10:15:00Z',
      duration_seconds: 12.5,
      width: 1080,
      height: 1920,
    }));
    expect(covered).toMatchObject({
      coverUrl: 'http://127.0.0.1:9000/bucket/shot.jpg.cover.jpg?sig=2',
      coverUrlExpiresAt: '2026-11-03T10:15:00Z',
      durationSeconds: 12.5,
      width: 1080,
      height: 1920,
    });
  });

  it('treats unusable cover and frame values as unknown', () => {
    const row = decodeAsset(asset({ cover_url: '', duration_seconds: -1, width: 0, height: 'tall' }));
    expect(row.coverUrl).toBeNull();
    expect(row.durationSeconds).toBeNull();
    expect(row.width).toBeNull();
    expect(row.height).toBeNull();
  });

  it('rejects a non-object payload', () => {
    expect(() => decodeAsset('nope')).toThrow('媒体资产响应格式错误');
    expect(() => decodeAsset(null)).toThrow('媒体资产响应格式错误');
  });

  it('rejects a non-numeric identity', () => {
    expect(() => decodeAsset(asset({ asset_id: 'abc' }))).toThrow('媒体资产响应格式错误');
  });

  it('decodes a page with its total', () => {
    const page = decodeAssetList({ items: [asset()], total: 1, limit: 100, offset: 0 });
    expect(page.items).toHaveLength(1);
    expect(page.total).toBe(1);
  });

  it('rejects a page whose items are not an array', () => {
    expect(() => decodeAssetList({ items: 'nope', total: 0, limit: 10, offset: 0 })).toThrow(
      '媒体资产响应格式错误',
    );
  });

  it('decodes an upload ticket and keeps the required headers', () => {
    const ticket = decodeUploadTicket({
      asset_id: 5,
      object_key: 'assets/2026-11-03/5-a.jpg',
      upload_url: 'https://minio.example/bucket/assets/2026-11-03/5-a.jpg?sig=1',
      upload_expires_at: '2026-11-03T10:15:00Z',
      required_headers: { 'Content-Type': 'image/jpeg' },
    });
    expect(ticket.assetId).toBe('5');
    expect(ticket.requiredHeaders['Content-Type']).toBe('image/jpeg');
  });

  it('rejects an upload ticket with a non-http url', () => {
    expect(() =>
      decodeUploadTicket({
        asset_id: 5,
        object_key: 'k',
        upload_url: 'file:///etc/passwd',
        upload_expires_at: '2026-11-03T10:15:00Z',
        required_headers: {},
      }),
    ).toThrow('媒体资产响应格式错误');
  });
});

describe('display-only byte formatting', () => {
  it('formats bytes below one KiB verbatim', () => {
    expect(displayBytes(512)).toBe('512 B');
  });

  it('formats MiB and GiB ranges', () => {
    expect(displayBytes(20 * 1024 * 1024)).toBe('20 MiB');
    expect(displayBytes(1024 * 1024 * 1024)).toBe('1.0 GiB');
  });

  it('returns a placeholder for unusable input', () => {
    expect(displayBytes('abc')).toBe('—');
  });
});

describe('display-only media metadata', () => {
  it('formats durations and frame sizes with placeholders', () => {
    expect(displayDuration(0)).toBe('0:00');
    expect(displayDuration(65)).toBe('1:05');
    expect(displayDuration(null)).toBe('—');
    expect(displayDuration(undefined)).toBe('—');
    expect(displayDimensions({ width: 1080, height: 1920 })).toBe('1080 × 1920');
    expect(displayDimensions({})).toBe('—');
    expect(displayDimensions({ width: 0, height: 720 })).toBe('—');
  });

  it('formats uploaded time with a placeholder', () => {
    expect(displayUploadedAt(null)).toBe('—');
    expect(displayUploadedAt('not a date')).toBe('—');
    expect(displayUploadedAt('2026-11-04T00:00:00Z')).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/);
  });
});

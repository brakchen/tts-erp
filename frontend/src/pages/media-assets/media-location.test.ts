import { describe, expect, it } from 'vitest';
import { assetSorts, hasAssetFilters, hasPackFilters, mediaQuery, readMediaState } from './media-location';

describe('media page address bar state', () => {
  it('offers the four server sorts in display order', () => {
    expect(assetSorts.map((item) => item.value)).toEqual(['created_desc', 'created_asc', 'filename_asc', 'filename_desc']);
    expect(assetSorts.map((item) => item.label)).toEqual(['最新入库', '最早入库', '名称 A→Z', '名称 Z→A']);
  });

  it('defaults to the pack tab with no filters and the newest-first sort', () => {
    expect(readMediaState('')).toEqual({
      view: 'packs',
      assetFilters: { keyword: '', kind: '' },
      packFilters: { keyword: '', category: '' },
      sort: 'created_desc',
      asset: null,
      pack: null,
    });
    expect(readMediaState('?view=unknown&sort=bogus&asset=abc&pack=0')).toMatchObject({
      view: 'packs', sort: 'created_desc', asset: null, pack: null,
    });
  });

  it('opens the all tab for a deep-linked asset and keeps the known view otherwise', () => {
    expect(readMediaState('?asset=7')).toMatchObject({ view: 'all', asset: '7', pack: null });
    expect(readMediaState('?view=videos&asset=7')).toMatchObject({ view: 'videos', asset: '7' });
    expect(readMediaState('?view=all&pack=9')).toMatchObject({ view: 'all', pack: '9' });
    expect(readMediaState('?pack=9&asset=7')).toMatchObject({ view: 'packs', pack: '9', asset: '7' });
  });

  it('reads asset filters only on the asset tabs and pack filters only on the pack tab', () => {
    const videos = readMediaState('?view=videos&keyword=%20TEST_kw%20&kind=image&category=x&sort=filename_desc');
    expect(videos).toMatchObject({
      view: 'videos',
      assetFilters: { keyword: 'TEST_kw', kind: '' },
      packFilters: { keyword: '', category: '' },
      sort: 'filename_desc',
    });
    const all = readMediaState('?view=all&kind=image&sort=unknown');
    expect(all).toMatchObject({ assetFilters: { keyword: '', kind: 'image' }, sort: 'created_desc' });
    const packs = readMediaState('?view=packs&keyword=%E6%A8%A1%E6%9D%BF&category=%E7%9F%AD%E8%A2%96');
    expect(packs).toMatchObject({
      packFilters: { keyword: '模板', category: '短袖' },
      assetFilters: { keyword: '', kind: '' },
      sort: 'created_desc',
    });
    expect(readMediaState('?view=all&kind=other').assetFilters.kind).toBe('');
  });

  it('writes only applied values for the current view', () => {
    expect(mediaQuery(readMediaState('?view=packs'))).toBe('?view=packs');
    expect(mediaQuery(readMediaState('?view=videos'))).toBe('?view=videos');
    expect(mediaQuery(readMediaState('?view=all&keyword=TEST_kw&kind=video&sort=filename_asc')))
      .toBe('?view=all&keyword=TEST_kw&kind=video&sort=filename_asc');
    expect(mediaQuery(readMediaState('?view=videos&kind=image&category=x')))
      .toBe('?view=videos');
    expect(mediaQuery(readMediaState('?view=packs&keyword=%E6%A8%A1%E6%9D%BF&category=%E7%9F%AD%E8%A2%96')))
      .toBe('?view=packs&keyword=%E6%A8%A1%E6%9D%BF&category=%E7%9F%AD%E8%A2%96');
    expect(mediaQuery({ ...readMediaState('?view=all'), asset: '9' })).toBe('?view=all&asset=9');
    expect(mediaQuery({ ...readMediaState('?view=packs'), pack: '9' })).toBe('?view=packs&pack=9');
    expect(mediaQuery({ ...readMediaState('?view=packs'), pack: '9', asset: '7' })).toBe('?view=packs&pack=9&asset=7');
  });

  it('reports whether the current view carries applied filters', () => {
    expect(hasAssetFilters(readMediaState('?view=all'))).toBe(false);
    expect(hasAssetFilters(readMediaState('?view=all&kind=image'))).toBe(true);
    expect(hasAssetFilters(readMediaState('?view=videos&keyword=TEST_kw'))).toBe(true);
    expect(hasAssetFilters(readMediaState('?view=videos&kind=image'))).toBe(false);
    expect(hasPackFilters(readMediaState('?view=packs'))).toBe(false);
    expect(hasPackFilters(readMediaState('?view=packs&category=TEST_cat'))).toBe(true);
  });
});

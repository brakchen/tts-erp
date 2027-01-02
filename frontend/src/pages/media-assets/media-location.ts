// Address-bar state for the media page. Only applied filters and the current
// view are written; typed drafts stay in component state.

export type MediaView = 'packs' | 'videos' | 'all';

export const assetSorts = [
  { value: 'created_desc', label: '最新入库' },
  { value: 'created_asc', label: '最早入库' },
  { value: 'filename_asc', label: '名称 A→Z' },
  { value: 'filename_desc', label: '名称 Z→A' },
] as const;

export type AssetSort = (typeof assetSorts)[number]['value'];

export const defaultAssetSort: AssetSort = 'created_desc';

export interface AssetFilterValues {
  keyword: string;
  kind: string;
}

export interface PackFilterValues {
  keyword: string;
  category: string;
}

export interface MediaArchiveState {
  view: MediaView;
  assetFilters: AssetFilterValues;
  packFilters: PackFilterValues;
  sort: AssetSort;
  asset: string | null;
  pack: string | null;
}

function identity(value: string | null): string | null {
  return value && /^[1-9]\d*$/.test(value) ? value : null;
}

function keyword(value: string | null): string {
  return (value ?? '').trim().slice(0, 120);
}

function kindOf(value: string | null): string {
  return value === 'image' || value === 'video' ? value : '';
}

function sortOf(value: string | null): AssetSort {
  return assetSorts.some((item) => item.value === value) ? value as AssetSort : defaultAssetSort;
}

export function readMediaState(search: string): MediaArchiveState {
  const params = new URLSearchParams(search);
  const asset = identity(params.get('asset'));
  const pack = identity(params.get('pack'));
  const rawView = params.get('view');
  // A preview opened inside a pack stays on the pack tab; a bare asset link opens 全部素材.
  const view: MediaView = rawView === 'videos'
    ? 'videos'
    : rawView === 'all' || (rawView === null && asset && !pack) ? 'all' : 'packs';
  const text = keyword(params.get('keyword'));
  return {
    view,
    assetFilters: view === 'packs'
      ? { keyword: '', kind: '' }
      : { keyword: text, kind: view === 'all' ? kindOf(params.get('kind')) : '' },
    packFilters: view === 'packs'
      ? { keyword: text, category: (params.get('category') ?? '').trim() }
      : { keyword: '', category: '' },
    sort: view === 'packs' ? defaultAssetSort : sortOf(params.get('sort')),
    asset,
    pack,
  };
}

export function mediaQuery(state: MediaArchiveState): string {
  const params = new URLSearchParams();
  params.set('view', state.view);
  if (state.view === 'packs') {
    if (state.packFilters.keyword) params.set('keyword', state.packFilters.keyword);
    if (state.packFilters.category) params.set('category', state.packFilters.category);
  } else {
    if (state.assetFilters.keyword) params.set('keyword', state.assetFilters.keyword);
    if (state.view === 'all' && state.assetFilters.kind) params.set('kind', state.assetFilters.kind);
    if (state.sort !== defaultAssetSort) params.set('sort', state.sort);
  }
  // A pack detail and a preview opened from it can be open at the same time.
  if (state.pack) params.set('pack', state.pack);
  if (state.asset) params.set('asset', state.asset);
  return '?' + params.toString();
}

export function hasAssetFilters(state: MediaArchiveState): boolean {
  return Boolean(state.assetFilters.keyword || (state.view === 'all' && state.assetFilters.kind));
}

export function hasPackFilters(state: MediaArchiveState): boolean {
  return Boolean(state.packFilters.keyword || state.packFilters.category);
}

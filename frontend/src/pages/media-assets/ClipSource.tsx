import type { Asset } from './contracts';

export default function ClipSource({ asset }: { asset: Asset }) {
  const sources = asset.usedByPacks ?? [];
  return <span className="clip-source">
    <span className="clip-source-name">{asset.filename}</span>
    {sources.length > 0 && <span className="clip-source-packs">
      {sources.map((pack) => `${pack.name} · 第 ${pack.position ?? '—'} 段`).join('；')}
    </span>}
  </span>;
}

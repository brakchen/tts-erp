import type { ReactNode } from 'react';
import { Card } from '@heroui/react';
import AssetPreview from './AssetPreview';
import type { Asset } from './contracts';

export default function AssetCard({ asset, root, overlay, selected = false, children }: {
  asset: Asset; root: string; overlay?: ReactNode; selected?: boolean; children: ReactNode;
}) {
  return <Card className={'media-box media-card media-linked-card shadow-none' + (selected ? ' media-card-selected' : '')}>
    <Card.Content className="media-card-content">
      <div className="media-card-cover" data-selected={selected ? 'true' : undefined}>
        <AssetPreview asset={asset} root={root} compact />
        {overlay}
      </div>
      {children}
    </Card.Content>
  </Card>;
}

import type { FrontendBootstrap } from '../../shared/contracts';
import type { Asset } from './contracts';
import { recordLink } from './media-ui';

export default function AssetReferences({ bootstrap, packs }: {
  bootstrap: FrontendBootstrap; packs?: Asset['usedByPacks'];
}) {
  if (!packs?.length) return null;
  return <section className="media-stack" aria-label="所在素材包">
    <h3 className="font-semibold">所在素材包</h3>
    <ul className="grid min-w-0 gap-2">{packs.map((pack) => {
      const href = recordLink(bootstrap, 'media-assets', 'pack', pack.packId);
      return <li key={pack.packId} className="[overflow-wrap:anywhere]">{href
        ? <a className="underline underline-offset-2" href={href}>{pack.name}</a> : pack.name}</li>;
    })}</ul>
  </section>;
}

import type { FrontendBootstrap } from '../shared/contracts';

/** Only the path identifies a page; the query belongs to the page instance. */
function pathOf(href: string): string {
  return href.split(/[?#]/, 1)[0];
}

/**
 * Resolve the navigation entry that owns a pathname.
 *
 * The server already filtered the catalog by permission, so an unknown path
 * is either not a page or not visible to this session. Both stay server-owned.
 */
export function pageIdFromPathname(bootstrap: FrontendBootstrap, pathname: string): string | undefined {
  const target = pathOf(pathname);
  for (const item of bootstrap.navigation) {
    if (pathOf(item.href) === target) return item.id;
  }
  return undefined;
}

/**
 * True when the client router may take over this anchor.
 *
 * Login, logout, OAuth callbacks, result pages, downloads, new tabs and
 * external links keep their native browser behaviour.
 */
export function isInterceptableAnchor(bootstrap: FrontendBootstrap, anchor: HTMLAnchorElement): boolean {
  if (anchor.hasAttribute('download')) return false;
  const target = anchor.getAttribute('target');
  if (target && target.toLowerCase() !== '_self') return false;
  const href = anchor.getAttribute('href');
  // A fragment only moves inside the current page; the browser scrolls there.
  if (!href || href.startsWith('#')) return false;
  let url: URL;
  try {
    url = new URL(anchor.href, document.baseURI);
  } catch {
    return false;
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return false;
  if (url.origin !== window.location.origin) return false;
  return pageIdFromPathname(bootstrap, url.pathname) !== undefined;
}

/** Only an unmodified left click may become a client-side navigation. */
export function shouldInterceptClick(event: MouseEvent): boolean {
  if (event.defaultPrevented) return false;
  if (event.button !== 0) return false;
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return false;
  return true;
}

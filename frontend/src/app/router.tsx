import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactElement, type ReactNode } from 'react';
import type { FrontendBootstrap } from '../shared/contracts';
import { pageLoader } from './page-loader';
import { isInterceptableAnchor, pageIdFromPathname, shouldInterceptClick } from './route';

export interface ClientRouter {
  pageId: string;
  locationKey: string;
  /** Changes on every accepted page swap; the page remounts when it changes. */
  renderKey: number;
  navigate(href: string): void;
  prefetch(href: string): void;
}

export interface ClientRouterOptions {
  /** True hands the navigation back to the browser (an unsaved-changes guard). */
  fallback?: () => boolean;
}

/**
 * Native navigation seam.
 *
 * The browser keeps its own "unsaved changes" prompt, so a guarded
 * navigation must leave the page instead of swapping it in place.
 */
export const nativeNavigation = {
  assign(href: string): void {
    window.location.assign(href);
  },
};

let activeNavigate: ((href: string) => void) | undefined;

/**
 * Navigate through the mounted client router, or leave through the browser when a
 * page renders without one (standalone page tests and embedded views).
 */
export function navigateTo(href: string): void {
  if (activeNavigate) activeNavigate(href);
  else nativeNavigation.assign(href);
}

interface RouterState {
  pageId: string;
  pathname: string;
  search: string;
  renderKey: number;
}

const RouterContext = createContext<ClientRouter | undefined>(undefined);

const reducedMotionQuery = '(prefers-reduced-motion: reduce)';

function prefersReducedMotion(): boolean {
  try {
    return window.matchMedia(reducedMotionQuery).matches;
  } catch {
    return false;
  }
}

type ViewTransitionCapable = Document & { startViewTransition?: (callback: () => void) => unknown };

/** Wrap the page swap in a view transition unless the visitor asked for less motion. */
function applySwap(swap: () => void): void {
  const transition = (document as ViewTransitionCapable).startViewTransition;
  if (typeof transition === 'function' && !prefersReducedMotion()) {
    transition.call(document, swap);
    return;
  }
  swap();
}

function anchorFromEvent(event: Event): HTMLAnchorElement | undefined {
  const target = event.target;
  if (!(target instanceof Element)) return undefined;
  const anchor = target.closest('a');
  return anchor instanceof HTMLAnchorElement ? anchor : undefined;
}

/** The live URL; a page may have changed the query with replaceState. */
function currentLocation(): { pathname: string; search: string } {
  return { pathname: window.location.pathname, search: window.location.search };
}

function resolveHref(href: string): URL | undefined {
  try {
    return new URL(href, window.location.href);
  } catch {
    return undefined;
  }
}

const depthKey = 'erpHistoryDepth';
const routerEntryKey = 'erpRouterEntry';
const pageEntryKey = 'erpPageEntry';
let depth = 0;
let tracking = false;
/** Who created the entry this document currently sits on. */
let currentOwnership: { router: boolean; page: boolean } = { router: false, page: false };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function ownershipOf(state: unknown): { router: boolean; page: boolean } {
  return {
    router: isRecord(state) && state[routerEntryKey] === true,
    page: isRecord(state) && state[pageEntryKey] === true,
  };
}

/**
 * Push a history entry the page owns. Traversals to and from it stay with the page,
 * which keeps its own position bookkeeping and its own guards.
 */
export function pushPageEntry(data: Record<string, unknown>, url: string | URL): void {
  window.history.pushState({ ...data, [routerEntryKey]: false, [pageEntryKey]: true }, '', url);
}

/**
 * Tag every entry this document creates with a depth, so a traversal can be undone
 * with history.go(). Restoring with pushState would discard the forward branch and
 * the entry that owns the unsaved work.
 */
function installHistoryTracking(): void {
  if (tracking) return;
  tracking = true;
  const history = window.history;
  const push = history.pushState.bind(history);
  const replace = history.replaceState.bind(history);
  history.pushState = (data, unused, url) => {
    depth += 1;
    const next = { ...(isRecord(data) ? data : {}), [depthKey]: depth };
    currentOwnership = ownershipOf(next);
    push(next, unused, url);
  };
  history.replaceState = (data, unused, url) => {
    const next = { ...(isRecord(data) ? data : {}), [depthKey]: depth };
    currentOwnership = ownershipOf(next);
    replace(next, unused, url);
  };
  const initial = { ...(isRecord(history.state) ? history.state : {}), [depthKey]: depth };
  currentOwnership = ownershipOf(initial);
  replace(initial, '', window.location.href);
}

function readDepth(state: unknown): number | undefined {
  return isRecord(state) && Number.isSafeInteger(state[depthKey]) ? (state[depthKey] as number) : undefined;
}

/**
 * Client-side navigation over the server-rendered navigation catalog.
 *
 * The server keeps every gate: this hook only switches the page inside the
 * catalog the server already approved for this session.
 */
export function useClientRouter(bootstrap: FrontendBootstrap, options?: ClientRouterOptions): ClientRouter {
  // Runs before a child effect can create a history entry.
  installHistoryTracking();
  const [state, setState] = useState<RouterState>(() => ({
    pageId: bootstrap.pageId,
    pathname: window.location.pathname,
    search: window.location.search,
    renderKey: 0,
  }));
  const fallbackRef = useRef(options?.fallback);
  const prefetched = useRef(new Map<string, Promise<unknown>>());
  const replay = useRef<{ href: string; depth: number } | undefined>(undefined);

  useEffect(() => { fallbackRef.current = options?.fallback; }, [options?.fallback]);

  /** remount=false follows an in-page traversal the page itself owns. */
  const swap = useCallback((next: { pageId: string; pathname: string; search: string }, remount: boolean) => {
    const apply = () => setState((previous) => ({
      ...next,
      renderKey: remount ? previous.renderKey + 1 : previous.renderKey,
    }));
    if (remount) applySwap(apply); else apply();
  }, []);

  const navigate = useCallback((href: string) => {
    // A guard that owns the browser prompt keeps the native navigation.
    if (fallbackRef.current?.()) {
      nativeNavigation.assign(href);
      return;
    }
    const url = resolveHref(href);
    const pageId = url ? pageIdFromPathname(bootstrap, url.pathname) : undefined;
    if (!url || !pageId) {
      // Not a client-rendered page: the server decides (and may refuse).
      nativeNavigation.assign(href);
      return;
    }
    const current = currentLocation();
    if (url.pathname === current.pathname && url.search === current.search) return;
    window.history.pushState({ [routerEntryKey]: true }, '', `${url.pathname}${url.search}${url.hash}`);
    // A new render identity even when the target matches the router's own snapshot:
    // a page may have changed the live query since the last swap.
    swap({ pageId, pathname: url.pathname, search: url.search }, true);
  }, [bootstrap, swap]);

  useEffect(() => {
    activeNavigate = navigate;
    return () => { if (activeNavigate === navigate) activeNavigate = undefined; };
  }, [navigate]);

  const prefetch = useCallback((href: string) => {
    const url = resolveHref(href);
    if (!url) return;
    const pageId = pageIdFromPathname(bootstrap, url.pathname);
    if (!pageId || prefetched.current.has(pageId)) return;
    let loading: Promise<unknown>;
    try {
      loading = pageLoader(pageId)();
    } catch {
      // No client module for this page; the navigation itself stays native.
      return;
    }
    prefetched.current.set(pageId, loading);
    loading.catch(() => { /* the page module reports its own failure */ });
  }, [bootstrap]);

  useEffect(() => {
    const onPopState = (event: PopStateEvent) => {
      const pathname = window.location.pathname;
      const search = window.location.search;
      const popped = readDepth(event.state);
      const delta = popped === undefined ? undefined : popped - depth;
      if (popped !== undefined) depth = popped;
      const leaving = currentOwnership;
      const target = ownershipOf(event.state);
      currentOwnership = target;
      const pending = replay.current;
      if (pending) {
        replay.current = undefined;
        if (popped === pending.depth) {
          // The restore traversal landed: now ask the browser to leave.
          nativeNavigation.assign(pending.href);
          return;
        }
      }
      const pageId = pageIdFromPathname(bootstrap, pathname);
      if (!pageId) {
        // The server owns unknown targets (permission, redirect or legacy page).
        window.location.reload();
        return;
      }
      // A page-owned entry keeps its own history and its own guards. A router-owned
      // entry is a real navigation even inside one page: the guard decides, and the
      // page remounts so it reads the restored URL again.
      const pageOwned = leaving.page || target.page;
      const routerOwned = leaving.router || target.router;
      if (pageId === state.pageId && (pageOwned || !routerOwned)) {
        swap({ pageId, pathname, search }, false);
        return;
      }
      if (fallbackRef.current?.()) {
        const href = `${pathname}${search}`;
        if (delta && popped !== undefined) {
          // Undo the traversal with history, keeping the forward branch and the
          // entry that owns the unsaved work, then leave through the browser.
          replay.current = { href, depth: popped - delta };
          window.history.go(-delta);
          return;
        }
        nativeNavigation.assign(href);
        return;
      }
      swap({ pageId, pathname, search }, true);
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, [bootstrap, state.pageId, swap]);

  useEffect(() => {
    const onClick = (event: MouseEvent) => {
      if (!shouldInterceptClick(event)) return;
      const anchor = anchorFromEvent(event);
      if (!anchor || !isInterceptableAnchor(bootstrap, anchor)) return;
      const href = anchor.getAttribute('href');
      if (!href) return;
      const url = resolveHref(href);
      const current = currentLocation();
      // The current page keeps the native reload, as it did before the router.
      if (url && url.pathname === current.pathname && url.search === current.search) return;
      event.preventDefault();
      navigate(href);
    };
    const onPrefetch = (event: Event) => {
      const anchor = anchorFromEvent(event);
      if (!anchor || !isInterceptableAnchor(bootstrap, anchor)) return;
      const href = anchor.getAttribute('href');
      if (href) prefetch(href);
    };
    // The capture phase is required: a press handler such as HeroUI's Link stops
    // click propagation, so a bubbling listener never sees a sidebar click.
    document.addEventListener('click', onClick, true);
    // pointerenter does not bubble, so the capture phase sees every entry.
    document.addEventListener('pointerenter', onPrefetch, true);
    document.addEventListener('focusin', onPrefetch, true);
    return () => {
      document.removeEventListener('click', onClick, true);
      document.removeEventListener('pointerenter', onPrefetch, true);
      document.removeEventListener('focusin', onPrefetch, true);
    };
  }, [bootstrap, navigate, prefetch]);

  return useMemo<ClientRouter>(() => ({
    pageId: state.pageId,
    locationKey: `${state.pathname}${state.search}`,
    renderKey: state.renderKey,
    navigate,
    prefetch,
  }), [state.pageId, state.pathname, state.search, state.renderKey, navigate, prefetch]);
}

export function RouterProvider({ bootstrap, children, options }: { bootstrap: FrontendBootstrap; children: ReactNode; options?: ClientRouterOptions }): ReactElement {
  const router = useClientRouter(bootstrap, options);
  return <RouterContext.Provider value={router}>{children}</RouterContext.Provider>;
}

/** The shared router; pages never receive the bootstrap to find the route. */
export function useRouter(): ClientRouter {
  const router = useContext(RouterContext);
  if (!router) throw new Error('useRouter 必须在 RouterProvider 内使用');
  return router;
}

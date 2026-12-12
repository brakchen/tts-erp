import type { ComponentType } from 'react';
import type { PageProps } from '../shared/contracts';

const loaders: Record<string, () => Promise<{ default: ComponentType<PageProps> }>> = {
  dashboard: () => import('../pages/dashboard'),
  'spu-roi': () => import('../pages/spu-profitability'),
  'focused-spus': () => import('../pages/spu-profitability'),
  'bi-cockpit': () => import('../pages/bi-cockpit'),
  'intercept-stats': () => import('../pages/intercept-stats'),
  'buy-assistant-refunds': () => import('../pages/buy-assistant-refunds'),
  'after-sales': () => import('../pages/after-sales'),
  shops: () => import('../pages/shops'),
  'ad-daily': () => import('../pages/ad-daily'),
  'sync-jobs': () => import('../pages/sync-jobs'),
  users: () => import('../pages/users'),
  'runtime-configs': () => import('../pages/runtime-configs'),
  'manual-costs': () => import('../pages/manual-costs'),
  'daily-video': () => import('../pages/daily-video'),
  'daily-video-devices': () => import('../pages/daily-video-devices'),
  'media-assets': () => import('../pages/media-assets'),
  'digital-humans': () => import('../pages/digital-humans'),
  runninghub: () => import('../pages/runninghub'),
  login: () => import('../pages/login'),
  'oauth-onboard': () => import('../pages/oauth-onboard'),
};

/** Code mapping only: page metadata and permissions remain backend-owned. */
export function pageLoader(pageId: string) {
  if (!Object.hasOwn(loaders, pageId)) throw new Error('当前页面未提供前端模块');
  return loaders[pageId];
}

const reloadGuardKey = 'erp-chunk-reload';
const startupGuardKey = 'erp-startup-reload';

/** Single owner of the reload side effect; tests substitute this seam. */
export const startupRecovery = {
  reload(): void {
    window.location.reload();
  },
  /** Successful boot disarms the server document's one-shot startup watchdog
   * (tts_erp_v2/api/v2/frontend_pages.py _STARTUP_WATCHDOG). */
  clearStartupGuard(): void {
    try {
      sessionStorage.removeItem(startupGuardKey);
    } catch {
      // Storage denial keeps the watchdog's one-shot guard armed for this tab.
    }
  },
};

/** A stale page references chunks the latest release replaced; one reload heals
 * it. The per-tab guard prevents a reload loop when the failure has another cause. */
function tryAutoReload(): boolean {
  try {
    if (sessionStorage.getItem(reloadGuardKey)) return false;
    sessionStorage.setItem(reloadGuardKey, '1');
  } catch {
    return false;
  }
  startupRecovery.reload();
  return true;
}

function clearReloadGuard(): void {
  try {
    sessionStorage.removeItem(reloadGuardKey);
  } catch {
    // Storage denial only keeps the one-shot guard armed; it expires with the tab.
  }
}

/** Page loader with one self-healing reload for stale release chunks. Router
 * prefetch keeps the raw loader: a background miss must never reload the page. */
export function lazyLoader(pageId: string) {
  const load = pageLoader(pageId);
  return () => load().then(
    (module) => {
      clearReloadGuard();
      return module;
    },
    (error: unknown) => {
      if (tryAutoReload()) return new Promise<never>(() => {});
      throw error;
    },
  );
}

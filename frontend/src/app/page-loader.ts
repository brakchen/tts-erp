import type { ComponentType } from 'react';
import type { PageProps } from '../shared/contracts';

const loaders: Record<string, () => Promise<{ default: ComponentType<PageProps> }>> = {
  dashboard: () => import('../pages/dashboard'),
  'spu-roi': () => import('../pages/spu-profitability'),
  'focused-spus': () => import('../pages/spu-profitability'),
  finance: () => import('../pages/finance'),
  'github-download': () => import('../pages/github-download'),
  'bi-cockpit': () => import('../pages/bi-cockpit'),
  'intercept-stats': () => import('../pages/intercept-stats'),
  'alibaba-refunds': () => import('../pages/alibaba-refunds'),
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
  'video-generation': () => import('../pages/video-generation'),
  'video-qc': () => import('../pages/video-qc'),
  'video-search': () => import('../pages/video-search'),
  login: () => import('../pages/login'),
  'oauth-onboard': () => import('../pages/oauth-onboard'),
};

/** Code mapping only: page metadata and permissions remain backend-owned. */
export function pageLoader(pageId: string) {
  if (!Object.hasOwn(loaders, pageId)) throw new Error('当前页面未提供前端模块');
  return loaders[pageId];
}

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

import type { ComponentType } from 'react';
import type { PageProps } from '../shared/contracts';

const loaders: Record<string, () => Promise<{ default: ComponentType<PageProps> }>> = {
  dashboard: () => import('../pages/dashboard'),
  'spu-roi': () => import('../pages/spu-profitability'),
  'focused-spus': () => import('../pages/spu-profitability'),
  'intercept-requests': () => import('../pages/intercept-requests'),
  'intercept-stats': () => import('../pages/intercept-stats'),
  'buy-assistant-refunds': () => import('../pages/buy-assistant-refunds'),
  shops: () => import('../pages/shops'),
  'enum-map': () => import('../pages/enum-map'),
  'ad-daily': () => import('../pages/ad-daily'),
  'sync-jobs': () => import('../pages/sync-jobs'),
  users: () => import('../pages/users'),
  'runtime-configs': () => import('../pages/runtime-configs'),
  'intercept-configs': () => import('../pages/intercept-configs'),
  'spu-profit-deterioration': () => import('../pages/spu-profit-deterioration'),
  'manual-costs': () => import('../pages/manual-costs'),
  'video-publish': () => import('../pages/video-publish'),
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

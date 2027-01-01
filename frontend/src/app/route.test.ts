import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import type { FrontendBootstrap } from '../shared/contracts';
import { isInterceptableAnchor, pageIdFromPathname, shouldInterceptClick } from './route';

const navigation = [
  { id: 'dashboard', label: '控制台', group: '总览', href: '/tts/v2/pages/dashboard' },
  { id: 'shops', label: '店铺注册', group: '基础设置', href: '/tts/v2/pages/shops' },
];

const bootstrap: FrontendBootstrap = {
  rootPath: '/tts',
  pageId: 'dashboard',
  releaseId: 'TEST_release',
  navigation,
};

const created: HTMLAnchorElement[] = [];

function anchor(attributes: Record<string, string>): HTMLAnchorElement {
  const element = document.createElement('a');
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  element.textContent = 'TEST_link';
  document.body.append(element);
  created.push(element);
  return element;
}

beforeEach(() => { window.history.replaceState(null, '', '/tts/v2/pages/dashboard'); });
afterEach(() => {
  created.splice(0).forEach((element) => { element.remove(); });
  window.history.replaceState(null, '', '/');
});

describe('pageIdFromPathname', () => {
  it('resolves the navigation entry that owns the path', () => {
    expect(pageIdFromPathname(bootstrap, '/tts/v2/pages/dashboard')).toBe('dashboard');
    expect(pageIdFromPathname(bootstrap, '/tts/v2/pages/shops')).toBe('shops');
  });

  it('compares the path only, not the query or the fragment', () => {
    expect(pageIdFromPathname(bootstrap, '/tts/v2/pages/shops?view=management')).toBe('shops');
    expect(pageIdFromPathname(bootstrap, '/tts/v2/pages/shops#top')).toBe('shops');
  });

  it('matches a navigation href that carries a query by its path', () => {
    const withQuery: FrontendBootstrap = {
      ...bootstrap,
      navigation: [...navigation, { id: 'ad-daily', label: '广告日明细', group: '经营分析', href: '/tts/v2/pages/ad-daily?range=7' }],
    };
    expect(pageIdFromPathname(withQuery, '/tts/v2/pages/ad-daily')).toBe('ad-daily');
  });

  it('keeps unknown, foreign and partial paths with the server', () => {
    expect(pageIdFromPathname(bootstrap, '/tts/v2/pages/unknown')).toBeUndefined();
    expect(pageIdFromPathname(bootstrap, '/v2/pages/dashboard')).toBeUndefined();
    expect(pageIdFromPathname(bootstrap, '/tts/v2/pages/dashboard-extra')).toBeUndefined();
    expect(pageIdFromPathname(bootstrap, '/tts/v2/auth/login')).toBeUndefined();
  });

  it('never invents a page for an empty catalog', () => {
    expect(pageIdFromPathname({ ...bootstrap, navigation: [] }, '/tts/v2/pages/dashboard')).toBeUndefined();
  });
});

describe('isInterceptableAnchor', () => {
  it('accepts a same-origin navigation link', () => {
    expect(isInterceptableAnchor(bootstrap, anchor({ href: '/tts/v2/pages/shops' }))).toBe(true);
    expect(isInterceptableAnchor(bootstrap, anchor({ href: '/tts/v2/pages/shops', target: '_self' }))).toBe(true);
  });

  it('keeps a new tab, a download and an external link native', () => {
    expect(isInterceptableAnchor(bootstrap, anchor({ href: '/tts/v2/pages/shops', target: '_blank' }))).toBe(false);
    expect(isInterceptableAnchor(bootstrap, anchor({ href: '/tts/v2/pages/shops', download: '' }))).toBe(false);
    expect(isInterceptableAnchor(bootstrap, anchor({ href: 'https://example.test/tts/v2/pages/shops' }))).toBe(false);
  });

  it('keeps unknown targets, other routes and fragments native', () => {
    expect(isInterceptableAnchor(bootstrap, anchor({ href: '/tts/v2/pages/unknown' }))).toBe(false);
    expect(isInterceptableAnchor(bootstrap, anchor({ href: '/tts/v2/auth/login' }))).toBe(false);
    expect(isInterceptableAnchor(bootstrap, anchor({ href: '#section' }))).toBe(false);
    expect(isInterceptableAnchor(bootstrap, anchor({}))).toBe(false);
  });
});

describe('shouldInterceptClick', () => {
  it('accepts a plain left click', () => {
    expect(shouldInterceptClick(new MouseEvent('click'))).toBe(true);
  });

  it('rejects other buttons and modified clicks', () => {
    expect(shouldInterceptClick(new MouseEvent('click', { button: 2 }))).toBe(false);
    expect(shouldInterceptClick(new MouseEvent('click', { ctrlKey: true }))).toBe(false);
    expect(shouldInterceptClick(new MouseEvent('click', { metaKey: true }))).toBe(false);
    expect(shouldInterceptClick(new MouseEvent('click', { shiftKey: true }))).toBe(false);
    expect(shouldInterceptClick(new MouseEvent('click', { altKey: true }))).toBe(false);
  });

  it('rejects a click whose default was already handled', () => {
    const event = new MouseEvent('click', { cancelable: true });
    event.preventDefault();
    expect(shouldInterceptClick(event)).toBe(false);
  });
});

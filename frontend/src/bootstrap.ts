import type { AuxiliaryPageData, FrontendBootstrap, MessagePageData, MessageSection, NavigationItem } from './shared/contracts';
import { pathFor } from './shared/api/paths';

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function nonempty(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0;
}

function readAuxiliaryData(value: unknown, pageId: string): AuxiliaryPageData {
  if (!isRecord(value) || value.kind !== pageId) throw new Error('辅助页面数据无效');
  if (pageId === 'oauth-onboard') return { kind: 'oauth-onboard' };
  if (!nonempty(value.title) || typeof value.message !== 'string'
    || !['success', 'danger', 'warning', 'default'].includes(String(value.tone))
    || !['shops', 'login', 'onboard'].includes(String(value.action)) || !Array.isArray(value.sections)) {
    throw new Error('结果页面数据无效');
  }
  const sections: MessageSection[] = value.sections.map((section: unknown) => {
    if (!isRecord(section) || typeof section.title !== 'string' || !Array.isArray(section.facts)) throw new Error('结果明细无效');
    return { title: section.title, facts: section.facts.map((fact: unknown) => {
      if (!isRecord(fact) || typeof fact.label !== 'string' || typeof fact.value !== 'string') throw new Error('结果字段无效');
      return { label: fact.label, value: fact.value };
    }) };
  });
  const data: MessagePageData = { kind: 'message', title: value.title, message: value.message,
    tone: value.tone as MessagePageData['tone'], action: value.action as MessagePageData['action'], sections };
  if (value.authorization !== undefined) {
    const link = value.authorization;
    if (!isRecord(link) || !nonempty(link.url) || typeof link.expiresAt !== 'string') throw new Error('授权链接数据无效');
    const url = new URL(link.url);
    if (!['http:', 'https:'].includes(url.protocol) || !url.hostname || url.username || url.password) throw new Error('授权链接地址无效');
    data.authorization = { url: link.url, expiresAt: link.expiresAt };
  }
  return data;
}

/** Validate the one backend-owned bootstrap before rendering any page. */
export function readBootstrap(): FrontendBootstrap {
  const node = document.getElementById('frontend-bootstrap');
  if (!node || node.getAttribute('type') !== 'application/json') throw new Error('缺少页面初始化数据');
  const value: unknown = JSON.parse(node.textContent ?? '');
  if (!isRecord(value) || typeof value.rootPath !== 'string' || !nonempty(value.pageId)
    || !nonempty(value.releaseId) || !Array.isArray(value.navigation)) {
    throw new Error('页面初始化数据格式无效');
  }
  pathFor(value.rootPath, '/');
  const navigation: NavigationItem[] = value.navigation.map((item: unknown) => {
    if (!isRecord(item) || !nonempty(item.id) || !nonempty(item.label)
      || typeof item.group !== 'string' || !nonempty(item.href)) throw new Error('导航数据格式无效');
    if (pathFor(value.rootPath as string, item.href) !== item.href) throw new Error('导航地址缺少部署前缀');
    return { id: item.id, label: item.label, group: item.group, href: item.href };
  });
  const bootstrap: FrontendBootstrap = { rootPath: value.rootPath, pageId: value.pageId, releaseId: value.releaseId, navigation };
  const hints = value.roleCapabilities;
  if (nonempty(value.preferenceSubject)) bootstrap.preferenceSubject = value.preferenceSubject;
  const pages = value.pageCapabilities;
  if (pages !== undefined) {
    if (!isRecord(pages) || !['runtimeConfigs', 'interceptConfigs', 'interceptStats', 'interceptRequests'].every((key) => typeof pages[key] === 'boolean')) {
      throw new Error('页面区域权限数据无效');
    }
    if (['spuStore', 'spuFocus'].some(key => pages[key] !== undefined && typeof pages[key] !== 'boolean')) {
      throw new Error('经营范围权限数据无效');
    }
    bootstrap.pageCapabilities = {
      ...(typeof pages.spuStore === 'boolean' && typeof pages.spuFocus === 'boolean'
        ? { spuStore: pages.spuStore, spuFocus: pages.spuFocus } : {}),
      runtimeConfigs: pages.runtimeConfigs as boolean, interceptConfigs: pages.interceptConfigs as boolean,
      interceptStats: pages.interceptStats as boolean, interceptRequests: pages.interceptRequests as boolean };
  }
  // Old documents remain readable; missing/malformed hints never enable writes.
  if (isRecord(hints) && typeof hints.readwrite === 'boolean' && typeof hints.admin === 'boolean') {
    bootstrap.roleCapabilities = { readwrite: hints.readwrite, admin: hints.admin };
  }
  if (value.pageId === 'login') {
    const next = value.loginNextPath;
    if (!nonempty(next) || pathFor(value.rootPath, next) !== next || navigation.length
      || !isRecord(hints) || hints.readwrite !== false || hints.admin !== false) {
      throw new Error('匿名登录初始化数据无效');
    }
    bootstrap.loginNextPath = next;
  }
  if (value.pageId === 'message' || value.pageId === 'oauth-onboard') {
    // Auxiliary pages cannot grant navigation/write hints. Callback and forbidden
    // results work anonymously and do not query the session or replay a command.
    if (navigation.length || !isRecord(hints) || hints.readwrite !== false || hints.admin !== false) {
      throw new Error('辅助页面权限数据无效');
    }
    bootstrap.pageData = readAuxiliaryData(value.pageData, value.pageId);
  }
  return bootstrap;
}

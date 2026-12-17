import { render, screen, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { FrontendBootstrap, MessagePageData } from '../../shared/contracts';
import MessagePage from './index';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

const data: MessagePageData = { kind: 'message', title: 'TEST_授权结果', message: 'TEST_已完成', tone: 'success',
  action: 'shops', sections: [{ title: 'TEST_店铺', facts: [{ label: '店铺 ID', value: 'TEST_9007199254740993' }] }] };
const bootstrap: FrontendBootstrap = { rootPath: '/tts', pageId: 'message', releaseId: 'TEST_release',
  navigation: [], roleCapabilities: { readwrite: false, admin: false }, pageData: data };
afterEach(() => vi.unstubAllGlobals());

it('renders completed facts and preserves long IDs without probing auth or replaying callbacks', () => {
  const fetch = vi.fn(); vi.stubGlobal('fetch', fetch);
  const view = render(<MessagePage bootstrap={bootstrap} />);
  expect(screen.getByText('TEST_已完成')).toBeVisible();
  expect(screen.getByText('TEST_9007199254740993')).toBeVisible();
  expect(screen.getByRole('link', { name: '前往店铺注册台' })).toHaveAttribute('href', '/tts/v2/pages/shops');
  view.rerender(<MessagePage bootstrap={bootstrap} />);
  expect(fetch).not.toHaveBeenCalled();
});

it('renders supplied text as text and uses a validated authorization URL only as a link', () => {
  const hostile = '<img src=x onerror=TEST_XSS>';
  const value: FrontendBootstrap = { ...bootstrap, pageData: { ...data, message: hostile,
    authorization: { url: 'https://services.tiktokshop.com/open/authorize?state=TEST_state', expiresAt: 'TEST_expiry' } } };
  render(<MessagePage bootstrap={value} />);
  expect(screen.getByText(hostile)).toBeVisible();
  expect(document.querySelector('img')).toBeNull();
  const link = screen.getByRole('link', { name: '打开授权页面' });
  expect(link).toHaveAttribute('href', 'https://services.tiktokshop.com/open/authorize?state=TEST_state');
  expect(link).toHaveAttribute('rel', 'noopener noreferrer');
});

it('mounts only the virtualized window of a long fact section and keeps its region label', () => {
  const facts = Array.from({ length: 200 }, (_, index) => ({ label: `字段 ${index}`, value: `TEST_fact_${index}` }));
  render(<MessagePage bootstrap={{ ...bootstrap, pageData: { ...data, sections: [{ title: 'TEST_长表格', facts }] } }} />);
  expect(screen.getByRole('region', { name: 'TEST_长表格' })).toBeVisible();
  const grid = screen.getByRole('grid', { name: 'TEST_长表格授权结果' });
  expect(grid).toHaveAttribute('aria-rowcount', '201');
  const rendered = within(grid).getAllByRole('row').filter((row) => within(row).queryAllByRole('columnheader').length === 0);
  expect(rendered.length).toBeGreaterThan(0);
  expect(rendered.length).toBeLessThan(200);
  expect(within(grid).getByText('TEST_fact_0')).toBeVisible();
  expect(within(grid).queryByText('TEST_fact_199')).toBeNull();
});

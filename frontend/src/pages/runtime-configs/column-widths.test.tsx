import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';
import ConfigList from './ConfigList';
import RevisionHistory from './RevisionHistory';
import SecretPanel from './SecretPanel';
import type { Item, Revision, Secret } from './contracts';

stubVirtualTableSizes();
// 运行配置表格的列最小宽度合计大于可用宽度：把本文件网格视口压到 700px，让列 minWidth 真正成为约束，同时保证右侧操作列仍在挂载窗口内。
Object.defineProperty(HTMLElement.prototype, 'clientWidth', {
  configurable: true,
  get(this: HTMLElement) { return this.closest('[data-erp-virtual-table]') ? 700 : 0; },
});

const items: Item[] = [{ configKey: 'TEST_config', displayName: 'TEST 配置', publishedVersion: 1, hasDraft: false, updatedAt: '2026-12-18T02:00:00+00:00', publishedAt: null, retiredAt: null }];
const revisions: Revision[] = [{ version: 1, payload: {}, comment: null, createdBy: 'TEST', createdAt: '2026-12-18T02:00:00+00:00' }];
const secrets: Secret[] = [{ name: 'TEST_secret', ref: 'secret://TEST_secret', fingerprint: 'TEST_fp', updatedAt: '2026-12-18T02:00:00+00:00', retiredAt: null }];

function width(grid: HTMLElement, name: string) {
  const header = within(grid).getByRole('columnheader', { name });
  const wrapper = header.closest<HTMLElement>('[role="presentation"]');
  if (!wrapper) throw new Error('缺少列包装层: ' + name);
  return Number.parseFloat(wrapper.style.width);
}

describe('运行配置表格列最小宽度', () => {
  it('运行配置列表的更新时间列不窄于内容所需宽度', () => {
    render(<ConfigList items={items} disabled={false} open={() => {}} />);
    const grid = screen.getByRole('grid', { name: '运行配置' });
    expect(width(grid, '更新时间（本地时间）')).toBeGreaterThanOrEqual(144);
  });

  it('发布历史的发布时间与操作列不窄于内容所需宽度', () => {
    render(<RevisionHistory rows={revisions} disabled={false} onUseRevision={() => {}} />);
    const grid = screen.getByRole('grid', { name: '发布历史' });
    expect(width(grid, '发布时间（本地时间）')).toBeGreaterThanOrEqual(144);
    expect(width(grid, '操作')).toBeGreaterThanOrEqual(248);
  });

  it('凭证元数据的操作列不窄于内容所需宽度', () => {
    render(<SecretPanel secrets={secrets} disabled={false} errors={{}} edited={() => {}} invalid={() => {}} save={async () => true} lifecycle={() => {}} dirty={() => {}} />);
    const grid = screen.getByRole('grid', { name: '凭证元数据' });
    expect(width(grid, '操作')).toBeGreaterThanOrEqual(304);
  });
});

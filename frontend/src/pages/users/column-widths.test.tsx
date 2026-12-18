import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';
import { RolesTable, SessionsTable, UsersTable } from './Tables';
import type { Catalog, Session, User } from './contracts';

// 会话表加宽后超过默认 1200px 视口，右侧列会被虚拟化裁掉而不挂载。
stubVirtualTableSizes({ viewportWidth: 1600 });

const userRows: User[] = [{ id: '1', username: 'TEST_user', displayName: 'TEST 用户', status: 'active', roles: ['admin', 'readwrite'], lastLoginAt: '2026-12-18T02:00:00+00:00', activeSessions: 2 }];
const catalog: Catalog = {
  roles: [{ code: 'TEST_role', name: 'TEST 角色', description: 'TEST 描述', apiTier: 'readwrite', isBuiltin: false, permissions: ['page:users:read', 'page:users:write'], userCount: 1 }],
  allPermissions: [{ code: 'page:users:read', label: '用户管理查看', group: 'TEST' }, { code: 'page:users:write', label: '用户管理写入', group: 'TEST' }],
};
const sessionRows: Session[] = [{ id: '1', createdAt: '2026-12-17T10:00:00+00:00', expiresAt: '2026-12-24T10:00:00+00:00', lastSeenAt: null, revokedAt: null, ip: '127.0.0.1', userAgent: 'TEST agent', active: true }];

function width(grid: HTMLElement, name: string) {
  const header = within(grid).getByRole('columnheader', { name });
  const wrapper = header.closest<HTMLElement>('[role="presentation"]');
  if (!wrapper) throw new Error('缺少列包装层: ' + name);
  return Number.parseFloat(wrapper.style.width);
}

describe('用户页面表格列最小宽度', () => {
  it('用户列表的用户名、显示名、角色、最后登录、操作列不窄于内容所需宽度', () => {
    render(<UsersTable rows={userRows} filtered={false} canManage blocked={false} onAction={() => {}} />);
    const grid = screen.getByRole('grid', { name: '用户列表' });
    expect(grid.className).toContain('min-w-[91rem]');
    expect(width(grid, '用户名')).toBeGreaterThanOrEqual(184);
    expect(width(grid, '显示名')).toBeGreaterThanOrEqual(200);
    expect(width(grid, '状态')).toBeGreaterThanOrEqual(72);
    expect(width(grid, '角色')).toBeGreaterThanOrEqual(184);
    expect(width(grid, '最后登录')).toBeGreaterThanOrEqual(264);
    expect(width(grid, '活跃会话数')).toBeGreaterThanOrEqual(100);
    expect(width(grid, '操作')).toBeGreaterThanOrEqual(440);
  });

  it('角色列表的描述、权限点、操作列不窄于内容所需宽度', () => {
    render(<RolesTable catalog={catalog} canManage blocked={false} onAction={() => {}} />);
    const grid = screen.getByRole('grid', { name: '角色列表' });
    expect(width(grid, '角色代码')).toBeGreaterThanOrEqual(100);
    expect(width(grid, '角色名称')).toBeGreaterThanOrEqual(108);
    expect(width(grid, '描述')).toBeGreaterThanOrEqual(200);
    expect(width(grid, 'API 档位')).toBeGreaterThanOrEqual(100);
    expect(width(grid, '类型')).toBeGreaterThanOrEqual(68);
    expect(width(grid, '权限点')).toBeGreaterThanOrEqual(264);
    expect(width(grid, '用户数')).toBeGreaterThanOrEqual(76);
    expect(width(grid, '操作')).toBeGreaterThanOrEqual(220);
  });

  it('用户会话的 User-Agent 与四个时间列不窄于内容所需宽度', () => {
    render(<SessionsTable rows={sessionRows} blocked={false} canManage onRevoke={() => {}} />);
    const grid = screen.getByRole('grid', { name: '用户会话' });
    expect(grid.className).toContain('min-w-[118rem]');
    expect(width(grid, '会话 ID')).toBeGreaterThanOrEqual(84);
    expect(width(grid, 'User-Agent')).toBeGreaterThanOrEqual(232);
    expect(width(grid, '创建时间')).toBeGreaterThanOrEqual(280);
    expect(width(grid, '到期时间')).toBeGreaterThanOrEqual(280);
    expect(width(grid, 'IP')).toBeGreaterThanOrEqual(140);
    expect(width(grid, '最后活跃')).toBeGreaterThanOrEqual(280);
    expect(width(grid, '吊销时间')).toBeGreaterThanOrEqual(280);
    expect(width(grid, '状态')).toBeGreaterThanOrEqual(84);
    expect(width(grid, '操作')).toBeGreaterThanOrEqual(124);
  });
});

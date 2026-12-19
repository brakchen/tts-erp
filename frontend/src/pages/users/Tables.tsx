import { Button, Table } from '@heroui/react';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import type { Catalog, Role, Session, User } from './contracts';

export type UserAction = 'detail' | 'sessions' | 'displayName' | 'roles' | 'password' | 'status';
export const shown = (value: string | null) => value === null || value === '' ? '—' : value;

export function UsersTable({ rows, filtered, canManage, blocked, onAction }: {
  rows: User[]; filtered: boolean; canManage: boolean; blocked: boolean;
  onAction: (action: UserAction, user: User) => void;
}) {
  return <VirtualizedTable variant="secondary" className="erp-table" aria-label="用户列表" contentClassName="min-w-[91rem] erp-table-content" scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': '用户表格', tabIndex: 0 }}>
        <Table.Header className="erp-table-head">
          <Table.Column className="erp-table-column" isRowHeader minWidth={184}>用户名</Table.Column>
          <Table.Column className="erp-table-column" minWidth={200}>显示名</Table.Column>
          <Table.Column className="erp-table-column" minWidth={72}>状态</Table.Column>
          <Table.Column className="erp-table-column" minWidth={184}>角色</Table.Column>
          <Table.Column className="erp-table-column" minWidth={264}>最后登录</Table.Column>
          <Table.Column className="erp-table-column" minWidth={100}>活跃会话数</Table.Column>
          <Table.Column className="erp-table-column" minWidth={440}>操作</Table.Column>
        </Table.Header>
        <Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">{filtered ? '无匹配用户' : '暂无用户'}</div>}>
          {rows.map((user) => {
            const actions: [UserAction, string][] = [
              ['displayName', '编辑显示名'], ['roles', '分配角色'],
              ['password', '重置密码'], ['status', user.status === 'active' ? '停用' : '启用'],
            ];
            return <Table.Row className="erp-table-row" id={user.id} key={user.id}>
              <Table.Cell className="erp-table-cell"><span className="block w-36 break-all">{user.username}</span></Table.Cell>
              <Table.Cell className="erp-table-cell"><span className="block w-40 break-all">{user.displayName}</span></Table.Cell>
              <Table.Cell className="erp-table-cell">{user.status === 'active' ? '启用' : user.status === 'disabled' ? '停用' : user.status}</Table.Cell>
              <Table.Cell className="erp-table-cell"><span className="block w-36 break-all">{user.roles.join('、') || '—'}</span></Table.Cell>
              <Table.Cell className="erp-table-cell">{shown(user.lastLoginAt)}</Table.Cell>
              <Table.Cell className="erp-table-cell">{user.activeSessions}</Table.Cell>
              <Table.Cell className="erp-table-cell" focusMode="child">
                <div className="flex flex-wrap gap-2 erp-table-actions">
                  <Button className="erp-table-action" variant="secondary" size="sm" isDisabled={blocked} onPress={() => onAction('detail', user)}>详情</Button>
                  <Button className="erp-table-action" variant="secondary" size="sm" isDisabled={blocked} onPress={() => onAction('sessions', user)}>会话</Button>
                  {canManage && actions.map(([kind, label]) => <Button className="erp-table-action" variant="secondary" size="sm" key={kind}
                    isDisabled={blocked} onPress={() => onAction(kind, user)}>{label}</Button>)}
                </div>
              </Table.Cell>
            </Table.Row>;
          })}
    </Table.Body>
  </VirtualizedTable>;
}

export function RolesTable({ catalog, canManage, blocked, onAction }: {
  catalog: Catalog; canManage: boolean; blocked: boolean;
  onAction: (kind: 'editRole' | 'deleteRole', role: Role) => void;
}) {
  return <VirtualizedTable variant="secondary" className="erp-table" aria-label="角色列表" contentClassName="min-w-[75rem] erp-table-content" scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': '角色表格', tabIndex: 0 }}>
        <Table.Header className="erp-table-head">
          <Table.Column className="erp-table-column" isRowHeader minWidth={100}>角色代码</Table.Column>
          <Table.Column className="erp-table-column" minWidth={108}>角色名称</Table.Column>
          <Table.Column className="erp-table-column" minWidth={200}>描述</Table.Column>
          <Table.Column className="erp-table-column" minWidth={100}>API 档位</Table.Column>
          <Table.Column className="erp-table-column" minWidth={68}>类型</Table.Column>
          <Table.Column className="erp-table-column" minWidth={264}>权限点</Table.Column>
          <Table.Column className="erp-table-column" minWidth={76}>用户数</Table.Column>
          <Table.Column className="erp-table-column" minWidth={220}>操作</Table.Column>
        </Table.Header>
        <Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">{'暂无角色'}</div>}>
          {catalog.roles.map((role) => <Table.Row className="erp-table-row" id={role.code} key={role.code}>
            <Table.Cell className="erp-table-cell">{role.code}</Table.Cell>
            <Table.Cell className="erp-table-cell">{role.name}</Table.Cell>
            <Table.Cell className="erp-table-cell"><span className="block w-40 break-all">{shown(role.description)}</span></Table.Cell>
            <Table.Cell className="erp-table-cell">{role.apiTier}</Table.Cell>
            <Table.Cell className="erp-table-cell">{role.isBuiltin ? '内置' : '自定义'}</Table.Cell>
            <Table.Cell className="erp-table-cell"><span className="block w-56 break-all">{role.permissions.map((code) =>
              catalog.allPermissions.find((p) => p.code === code)?.label ?? code).join('、') || '—'}</span></Table.Cell>
            <Table.Cell className="erp-table-cell">{role.userCount}</Table.Cell>
            <Table.Cell className="erp-table-cell" focusMode="child"><div className="flex flex-wrap gap-2 erp-table-actions">
              <Button className="erp-table-action" variant="secondary" size="sm" isDisabled={!canManage || blocked || role.isBuiltin && role.code === 'admin'}
                onPress={() => onAction('editRole', role)}>编辑角色</Button>
              <Button className="erp-table-action" size="sm" variant="danger" isDisabled={!canManage || blocked || role.isBuiltin}
                onPress={() => onAction('deleteRole', role)}>删除角色</Button>
            </div></Table.Cell>
          </Table.Row>)}
    </Table.Body>
  </VirtualizedTable>;
}

export function SessionsTable({ rows, blocked, canManage, onRevoke }: {
  rows: Session[]; blocked: boolean; canManage: boolean; onRevoke: (id: string) => void;
}) {
  return <VirtualizedTable variant="secondary" className="erp-table" aria-label="用户会话" contentClassName="min-w-[118rem] erp-table-content" scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': '会话表格', tabIndex: 0 }}>
        <Table.Header className="erp-table-head">
          <Table.Column className="erp-table-column" isRowHeader minWidth={84}>会话 ID</Table.Column>
          <Table.Column className="erp-table-column" minWidth={280}>创建时间</Table.Column>
          <Table.Column className="erp-table-column" minWidth={280}>到期时间</Table.Column>
          <Table.Column className="erp-table-column" minWidth={140}>IP</Table.Column>
          <Table.Column className="erp-table-column" minWidth={232}>User-Agent</Table.Column>
          <Table.Column className="erp-table-column" minWidth={280}>最后活跃</Table.Column>
          <Table.Column className="erp-table-column" minWidth={280}>吊销时间</Table.Column>
          <Table.Column className="erp-table-column" minWidth={84}>状态</Table.Column>
          <Table.Column className="erp-table-column" minWidth={124}>操作</Table.Column>
        </Table.Header>
        <Table.Body className="erp-table-body" renderEmptyState={() => <div className="erp-table-empty">{'该用户暂无会话'}</div>}>
          {rows.map((session) => <Table.Row className="erp-table-row" id={session.id} key={session.id}>
            <Table.Cell className="erp-table-cell">{session.id}</Table.Cell>
            <Table.Cell className="erp-table-cell">{session.createdAt}</Table.Cell>
            <Table.Cell className="erp-table-cell">{session.expiresAt}</Table.Cell>
            <Table.Cell className="erp-table-cell">{shown(session.ip)}</Table.Cell>
            <Table.Cell className="erp-table-cell"><span className="block w-48 break-all">{shown(session.userAgent)}</span></Table.Cell>
            <Table.Cell className="erp-table-cell">{shown(session.lastSeenAt)}</Table.Cell>
            <Table.Cell className="erp-table-cell">{shown(session.revokedAt)}</Table.Cell>
            <Table.Cell className="erp-table-cell">{session.revokedAt !== null ? '已吊销' : session.active ? '活跃' : '已过期'}</Table.Cell>
            <Table.Cell className="erp-table-cell" focusMode="child"><Button className="erp-table-action" size="sm" variant="danger"
              isDisabled={!canManage || blocked || !session.active} onPress={() => onRevoke(session.id)}>吊销此会话</Button></Table.Cell>
          </Table.Row>)}
    </Table.Body>
  </VirtualizedTable>;
}

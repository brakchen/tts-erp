import { Button, Table } from '@heroui/react';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import type { Item } from './contracts';

function displayTime(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short' }).format(date);
}
export default function ConfigList({ items, disabled, open }: { items: Item[]; disabled: boolean; open: (item: Item) => void }) {
  return <VirtualizedTable variant="secondary" className="erp-table runtime-config-list" aria-label="运行配置" contentClassName="erp-table-content runtime-config-table min-w-[46rem]" scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': '运行配置列表', tabIndex: 0 }}>
    <Table.Header className="erp-table-head runtime-config-head"><Table.Column className="erp-table-column" isRowHeader minWidth={320}>配置</Table.Column><Table.Column className="erp-table-column" minWidth={128}>发布状态</Table.Column><Table.Column className="erp-table-column" minWidth={112}>草稿</Table.Column><Table.Column className="erp-table-column" minWidth={164}>更新时间（本地时间）</Table.Column></Table.Header>
    <Table.Body className="erp-table-body runtime-config-body" renderEmptyState={() => <div className="erp-table-empty">暂无配置，可通过“新建配置”创建</div>}>{items.map((item) => <Table.Row className="erp-table-row runtime-config-row" key={item.configKey} id={item.configKey}>
      <Table.Cell className="erp-table-cell runtime-config-name" focusMode="child"><Button className="whitespace-normal text-left" size="sm" variant="ghost" aria-label={`打开配置 ${item.displayName}`} isDisabled={disabled} onPress={() => open(item)}>{item.displayName}</Button><code className="block text-muted break-all">{item.configKey}</code></Table.Cell>
      <Table.Cell className="erp-table-cell"><span className="runtime-config-badge">{item.retiredAt ? '已停用' : item.publishedVersion === null ? '尚未发布' : `已发布 v${item.publishedVersion}`}</span></Table.Cell>
      <Table.Cell className="erp-table-cell">{item.hasDraft ? '待发布草稿' : '无草稿'}</Table.Cell><Table.Cell className="erp-table-cell runtime-config-time"><time dateTime={item.updatedAt}>{displayTime(item.updatedAt)}</time></Table.Cell>
    </Table.Row>)}</Table.Body>
  </VirtualizedTable>;
}

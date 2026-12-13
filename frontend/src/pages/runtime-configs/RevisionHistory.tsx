import { Button, Disclosure, Table } from '@heroui/react';
import type { Revision } from './contracts';
import { stringifyRuntime } from './json';

function displayTime(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium' }).format(date);
}

export default function RevisionHistory({ rows, disabled, useRevision }: { rows: Revision[]; disabled: boolean; useRevision: (row: Revision) => void }) {
  return <section className="erp-panel space-y-4" aria-label="发布历史">
    <div className="space-y-1">
      <h2 className="text-xl font-semibold">发布历史</h2>
      <p className="text-muted">按版本从新到旧排列，时间为本地时间。“使用此版本”会把该版本内容带入编辑器，检查并确认发布后才会生效。</p>
    </div>
    <Table variant="secondary" className="erp-table runtime-config-list"><Table.ScrollContainer className="erp-table-scroll" tabIndex={0} role="region" aria-label="发布历史列表"><Table.Content aria-label="发布历史" className="erp-table-content runtime-config-table">
      <Table.Header className="erp-table-head runtime-config-head"><Table.Column className="erp-table-column" isRowHeader>版本</Table.Column><Table.Column className="erp-table-column">发布时间（本地时间）</Table.Column><Table.Column className="erp-table-column">发布说明</Table.Column><Table.Column className="erp-table-column">操作人</Table.Column><Table.Column className="erp-table-column">操作</Table.Column></Table.Header>
      <Table.Body className="erp-table-body runtime-config-body" renderEmptyState={() => <div className="erp-table-empty">尚无发布历史</div>}>{rows.map((row) => <Table.Row className="erp-table-row runtime-config-row" key={row.version} id={`v${row.version}`}>
        <Table.Cell className="erp-table-cell runtime-config-rev-version"><code>v{row.version}</code></Table.Cell>
        <Table.Cell className="erp-table-cell runtime-config-rev-time"><time dateTime={row.createdAt}>{displayTime(row.createdAt)}</time></Table.Cell>
        <Table.Cell className="erp-table-cell runtime-config-rev-comment"><span className="break-all">{row.comment ?? '无发布说明'}</span></Table.Cell>
        <Table.Cell className="erp-table-cell runtime-config-rev-operator">{row.createdBy}</Table.Cell>
        <Table.Cell className="erp-table-cell"><div className="flex items-center gap-2">
          <Disclosure><Disclosure.Heading><Disclosure.Trigger type="button">查看 v{row.version} 内容<Disclosure.Indicator /></Disclosure.Trigger></Disclosure.Heading><Disclosure.Content><Disclosure.Body><pre className="whitespace-pre-wrap break-all">{stringifyRuntime(row.payload, 2)}</pre></Disclosure.Body></Disclosure.Content></Disclosure>
          <Button size="sm" variant="secondary" isDisabled={disabled} onPress={() => useRevision(row)}>使用 v{row.version} 内容</Button>
        </div></Table.Cell>
      </Table.Row>)}</Table.Body>
    </Table.Content></Table.ScrollContainer></Table>
  </section>;
}

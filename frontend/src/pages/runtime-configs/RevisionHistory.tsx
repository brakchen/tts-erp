import { useState } from 'react';
import { Button, Modal, Table } from '@heroui/react';
import { VirtualizedTable } from '../../shared/table/VirtualizedTable';
import type { Revision } from './contracts';
import { stringifyRuntime } from './json';

function displayTime(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium' }).format(date);
}

export default function RevisionHistory({ rows, disabled, onUseRevision }: { rows: Revision[]; disabled: boolean; onUseRevision: (row: Revision) => void }) {
  const [viewing, setViewing] = useState<Revision | null>(null);
  return <section className="erp-panel space-y-4" aria-label="发布历史">
    <div className="space-y-1">
      <h2 className="text-xl font-semibold">发布历史</h2>
      <p className="text-muted">按版本从新到旧排列，时间为本地时间。“使用此版本”会把该版本内容带入编辑器，检查并确认发布后才会生效。</p>
    </div>
    <VirtualizedTable variant="secondary" className="erp-table runtime-config-list" aria-label="发布历史" contentClassName="erp-table-content runtime-config-table min-w-[66rem]" scrollContainerProps={{ className: 'erp-table-scroll', role: 'region', 'aria-label': '发布历史列表', tabIndex: 0 }}>
      <Table.Header className="erp-table-head runtime-config-head"><Table.Column className="erp-table-column" isRowHeader minWidth={72}>版本</Table.Column><Table.Column className="erp-table-column" minWidth={180}>发布时间（本地时间）</Table.Column><Table.Column className="erp-table-column" minWidth={320}>发布说明</Table.Column><Table.Column className="erp-table-column" minWidth={216}>操作人</Table.Column><Table.Column className="erp-table-column" minWidth={248}>操作</Table.Column></Table.Header>
      <Table.Body className="erp-table-body runtime-config-body" renderEmptyState={() => <div className="erp-table-empty">尚无发布历史</div>}>{rows.map((row) => <Table.Row className="erp-table-row runtime-config-row" key={row.version} id={`v${row.version}`}>
        <Table.Cell className="erp-table-cell runtime-config-rev-version"><code>v{row.version}</code></Table.Cell>
        <Table.Cell className="erp-table-cell runtime-config-rev-time"><time dateTime={row.createdAt}>{displayTime(row.createdAt)}</time></Table.Cell>
        <Table.Cell className="erp-table-cell runtime-config-rev-comment"><span className="break-all">{row.comment ?? '无发布说明'}</span></Table.Cell>
        <Table.Cell className="erp-table-cell runtime-config-rev-operator">{row.createdBy}</Table.Cell>
        <Table.Cell className="erp-table-cell"><div className="flex items-center gap-2">
          <Button size="sm" variant="secondary" aria-label={`查看 v${row.version} 内容`} onPress={() => setViewing(row)}>查看内容</Button>
          <Button size="sm" variant="secondary" isDisabled={disabled} onPress={() => onUseRevision(row)}>使用 v{row.version} 内容</Button>
        </div></Table.Cell>
      </Table.Row>)}</Table.Body>
    </VirtualizedTable>
    <Modal.Backdrop isOpen={viewing !== null} onOpenChange={(open) => { if (!open) setViewing(null); }}>
      <Modal.Container scroll="inside"><Modal.Dialog>
        <Modal.CloseTrigger aria-label={viewing ? `关闭 v${viewing.version} 内容` : '关闭版本内容'} />
        <Modal.Header><Modal.Heading>{viewing ? `v${viewing.version} 内容` : ''}</Modal.Heading></Modal.Header>
        {viewing && <Modal.Body className="space-y-3">
          <p className="text-sm text-muted"><time dateTime={viewing.createdAt}>{displayTime(viewing.createdAt)}</time> · {viewing.createdBy} · {viewing.comment ?? '无发布说明'}</p>
          <section aria-label={`v${viewing.version} 配置内容`}><pre className="runtime-config-view-pre">{stringifyRuntime(viewing.payload, 2)}</pre></section>
        </Modal.Body>}
        {viewing && <Modal.Footer>
          <Button variant="secondary" onPress={() => setViewing(null)}>关闭</Button>
          <Button isDisabled={disabled} onPress={() => { onUseRevision(viewing); setViewing(null); }}>使用 v{viewing.version} 内容</Button>
        </Modal.Footer>}
      </Modal.Dialog></Modal.Container>
    </Modal.Backdrop>
  </section>;
}

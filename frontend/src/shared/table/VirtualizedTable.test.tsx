import { Table } from '@heroui/react';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';
import { VirtualizedTable } from './VirtualizedTable';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

interface Row {
  id: string;
  name: string;
  value: string;
}

function makeRows(count: number): Row[] {
  return Array.from({ length: count }, (_, index) => ({
    id: `row-${index}`,
    name: `名称 ${index}`,
    value: `值 ${index}`,
  }));
}

function renderTable(rows: Row[], props: Partial<React.ComponentProps<typeof VirtualizedTable>> = {}) {
  return render(
    <VirtualizedTable aria-label="测试表格" {...props}>
      <Table.Header>
        <Table.Column isRowHeader>名称</Table.Column>
        <Table.Column>数值</Table.Column>
      </Table.Header>
      <Table.Body renderEmptyState={() => <div>暂无数据</div>}>
        {rows.map((row) => (
          <Table.Row key={row.id} id={row.id}>
            <Table.Cell>{row.name}</Table.Cell>
            <Table.Cell>{row.value}</Table.Cell>
          </Table.Row>
        ))}
      </Table.Body>
    </VirtualizedTable>,
  );
}

describe('VirtualizedTable', () => {
  it('渲染表头与首屏数据行', () => {
    renderTable(makeRows(3));

    const grid = screen.getByRole('grid', { name: '测试表格' });
    expect(within(grid).getByRole('columnheader', { name: '名称' })).toBeVisible();
    expect(within(grid).getByRole('columnheader', { name: '数值' })).toBeVisible();
    expect(within(grid).getByRole('rowheader', { name: '名称 0' })).toBeVisible();
    expect(within(grid).getAllByRole('row')).toHaveLength(4);
  });

  it('大数据量只渲染可视窗口内的行', () => {
    renderTable(makeRows(1000));

    const grid = screen.getByRole('grid', { name: '测试表格' });
    const renderedRows = within(grid).getAllByRole('row');
    expect(renderedRows.length).toBeGreaterThan(1);
    expect(renderedRows.length).toBeLessThan(100);
    expect(grid).toHaveAttribute('aria-rowcount', '1001');
    expect(within(grid).getByRole('rowheader', { name: '名称 0' })).toBeVisible();
    expect(within(grid).queryByRole('rowheader', { name: '名称 999' })).toBeNull();
  });

  it('空数据渲染空状态', () => {
    renderTable([]);

    expect(screen.getByText('暂无数据')).toBeVisible();
  });

  it('透传表格根节点与内容节点类名', () => {
    const { container } = renderTable(makeRows(2), {
      className: 'erp-table',
      contentClassName: 'erp-table-content',
    });

    expect(container.querySelector('.erp-table')).not.toBeNull();
    expect(container.querySelector('.erp-table-content')).not.toBeNull();
  });

  it('把横向滚动区的可见宽度发布给空态', () => {
    const observeMock = vi.fn();
    const unobserveMock = vi.fn();
    const disconnectMock = vi.fn();
    vi.stubGlobal('ResizeObserver', class { observe = observeMock; unobserve = unobserveMock; disconnect = disconnectMock; });
    try {
      const { container } = renderTable([]);
      const scroller = container.querySelector('.erp-table-scroll') as HTMLElement;
      expect(scroller.style.getPropertyValue('--erp-scroll-width')).toBe('1200px');
      expect(observeMock).toHaveBeenCalledWith(scroller);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('默认提供可滚动的高度上限', () => {
    renderTable(makeRows(2));

    const grid = screen.getByRole('grid', { name: '测试表格' });
    expect(grid.style.overflow).toBe('auto');
    expect(grid.style.maxHeight).not.toBe('');
  });

  it('透传排序属性并响应表头点击', async () => {
    const onSortChange = vi.fn();
    render(
      <VirtualizedTable
        aria-label="排序表格"
        sortDescriptor={{ column: 'name', direction: 'ascending' }}
        onSortChange={onSortChange}
      >
        <Table.Header>
          <Table.Column id="name" isRowHeader allowsSorting>名称</Table.Column>
          <Table.Column id="value">数值</Table.Column>
        </Table.Header>
        <Table.Body>
          <Table.Row id="row-0">
            <Table.Cell>名称 0</Table.Cell>
            <Table.Cell>值 0</Table.Cell>
          </Table.Row>
        </Table.Body>
      </VirtualizedTable>,
    );

    const header = screen.getByRole('columnheader', { name: '名称' });
    expect(header).toHaveAttribute('aria-sort', 'ascending');
    await userEvent.click(header);
    expect(onSortChange).toHaveBeenCalledTimes(1);
  });

  it('透传行动作', async () => {
    const onRowAction = vi.fn();
    render(
      <VirtualizedTable aria-label="动作表格" onRowAction={onRowAction}>
        <Table.Header>
          <Table.Column isRowHeader>名称</Table.Column>
        </Table.Header>
        <Table.Body>
          <Table.Row id="row-0">
            <Table.Cell>名称 0</Table.Cell>
          </Table.Row>
        </Table.Body>
      </VirtualizedTable>,
    );

    await userEvent.click(screen.getByRole('rowheader', { name: '名称 0' }));
    expect(onRowAction).toHaveBeenCalledWith('row-0');
  });

  it('标记表格根节点，供测试环境的尺寸桩限定范围', () => {
    const { container } = renderTable(makeRows(2));

    expect(container.querySelector('[data-erp-virtual-table]')).not.toBeNull();
  });

  it('只对表格内部元素提供虚拟化尺寸，外部保持 jsdom 默认值', () => {
    render(
      <>
        <div data-testid="outside" />
        <VirtualizedTable aria-label="测试表格">
          <Table.Header>
            <Table.Column isRowHeader>名称</Table.Column>
            <Table.Column>数值</Table.Column>
          </Table.Header>
          <Table.Body>
            <Table.Row id="row-0">
              <Table.Cell>名称 0</Table.Cell>
              <Table.Cell>值 0</Table.Cell>
            </Table.Row>
          </Table.Body>
        </VirtualizedTable>
      </>,
    );

    // jsdom 没有布局：未打桩的元素宽度为 0，表格内部的桩值为 1200（见 test/virtual-table-size-stub.ts）。
    expect(screen.getByTestId('outside').clientWidth).toBe(0);
    expect(screen.getByRole('grid', { name: '测试表格' }).clientWidth).toBe(1200);
  });
});

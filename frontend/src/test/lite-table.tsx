import { Children, cloneElement, createContext, isValidElement, useContext } from 'react';
import type { PropsWithChildren, ReactElement, ReactNode } from 'react';

interface SortDescriptor {
  column: string;
  direction: 'ascending' | 'descending';
}
interface SortContextValue {
  descriptor?: SortDescriptor;
  onSortChange?: (descriptor: SortDescriptor) => void;
}
const SortContext = createContext<SortContextValue>({});

function Root({ children, className }: PropsWithChildren<{ className?: string }>) {
  return <div className={className} data-erp-virtual-table="">{children}</div>;
}

function ScrollContainer({ children, className, 'aria-label': ariaLabel }: PropsWithChildren<{ className?: string; 'aria-label'?: string }>) {
  // biome-ignore lint/a11y/noNoninteractiveTabindex: 这是表格横向滚动区域的测试替身，与真实滚动容器（src/shared/table/VirtualizedTable.tsx 的 role="region" + tabIndex={0}）一致，tabIndex 用于让键盘能滚动该区域。
  return <section className={className} aria-label={ariaLabel} tabIndex={0}>{children}</section>;
}

function Content({ children, 'aria-label': ariaLabel, className, id, sortDescriptor, onSortChange }: PropsWithChildren<{
  'aria-label'?: string;
  className?: string;
  id?: string;
  sortDescriptor?: SortDescriptor;
  onSortChange?: (descriptor: SortDescriptor) => void;
}>) {
  const body = Children.toArray(children).find(
    (child): child is ReactElement<{ children?: ReactNode }> => isValidElement(child) && child.type === Body,
  );
  const rowCount = body ? Children.count(body.props.children) + 1 : 1;
  // biome-ignore lint/a11y/noNoninteractiveElementToInteractiveRole: role="grid" 是这个表格组件的语义必需项，测试用 getByRole('grid') 定位表格，删掉会破坏测试与读屏语义。
  return <SortContext.Provider value={{ descriptor: sortDescriptor, onSortChange }}><table id={id} role="grid" aria-label={ariaLabel} aria-rowcount={rowCount} className={className}>{children}</table></SortContext.Provider>;
}

function Header({ children, className }: PropsWithChildren<{ className?: string }>) {
  return <thead className={className}><tr>{children}</tr></thead>;
}

function Column({ children, className, id, allowsSorting = true }: PropsWithChildren<{
  className?: string;
  id?: string;
  allowsSorting?: boolean;
  children?: ReactNode | ((state: { sortDirection?: 'ascending' | 'descending' }) => ReactNode);
}>) {
  const { descriptor, onSortChange } = useContext(SortContext);
  const sortDirection = descriptor && descriptor.column === id ? descriptor.direction : undefined;
  const direction = sortDirection === 'ascending' ? 'descending' : 'ascending';
  return <th
    className={className}
    scope="col"
    aria-sort={sortDirection}
    tabIndex={allowsSorting ? 0 : undefined}
    onClick={() => { if (allowsSorting && id) onSortChange?.({ column: id, direction }); }}
    onKeyDown={(event) => {
      if (allowsSorting && id && (event.key === 'Enter' || event.key === ' ')) {
        event.preventDefault();
        onSortChange?.({ column: id, direction });
      }
    }}
  >{typeof children === 'function' ? children({ sortDirection }) : children}</th>;
}

function SortableColumnHeader({ children, className }: PropsWithChildren<{ className?: string }>) {
  return <span className={className}>{children}</span>;
}

function Body({ children, renderEmptyState }: PropsWithChildren<{ renderEmptyState?: () => ReactNode }>) {
  if (Children.count(children) === 0) return <tbody><tr><td>{renderEmptyState?.()}</td></tr></tbody>;
  return <tbody>{children}</tbody>;
}

function Row({ children, className, id }: PropsWithChildren<{ className?: string; id?: string }>) {
  return <tr id={id} className={className}>{Children.map(children, (child, index) => (
    index === 0 && isValidElement<{ isRowHeader?: boolean }>(child) && child.type === Cell
      ? cloneElement(child, { isRowHeader: true })
      : child
  ))}</tr>;
}

function Cell({ children, className, isRowHeader = false }: PropsWithChildren<{ className?: string; isRowHeader?: boolean }>) {
  return <td role={isRowHeader ? 'rowheader' : 'gridcell'} className={className}>{children}</td>;
}

export const Table = Object.assign(Root, {
  ScrollContainer,
  Content,
  Header,
  Column,
  SortableColumnHeader,
  Body,
  Row,
  Cell,
});

export function VirtualizedTable({ children, className, 'aria-label': ariaLabel, contentClassName, id, scrollContainerProps, sortDescriptor, onSortChange }: PropsWithChildren<{
  className?: string;
  'aria-label'?: string;
  id?: string;
  contentClassName?: string;
  scrollContainerProps?: { className?: string; 'aria-label'?: string };
  sortDescriptor?: SortDescriptor;
  onSortChange?: (descriptor: SortDescriptor) => void;
}>) {
  return (
    <Table className={className}>
      <Table.ScrollContainer className={scrollContainerProps?.className} aria-label={scrollContainerProps?.['aria-label'] ?? (ariaLabel ? `${ariaLabel}横向滚动区域` : undefined)}>
        <Table.Content id={id} aria-label={ariaLabel} className={contentClassName} sortDescriptor={sortDescriptor} onSortChange={onSortChange}>{children}</Table.Content>
      </Table.ScrollContainer>
    </Table>
  );
}

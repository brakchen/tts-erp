import { Table } from '@heroui/react';
import type { ComponentProps, CSSProperties, ReactNode } from 'react';
import { useEffect, useMemo, useRef } from 'react';
import { TableLayout, Virtualizer } from 'react-aria-components';

type TableRootProps = ComponentProps<typeof Table>;
type TableContentProps = ComponentProps<typeof Table.Content>;
type ScrollContainerProps = ComponentProps<typeof Table.ScrollContainer>;

/** Default viewport height of the scrollable table area. */
export const DEFAULT_MAX_HEIGHT = '70vh';
/** Default estimated row height in px, matching `.erp-table-cell`. */
export const DEFAULT_ESTIMATED_ROW_HEIGHT = 64;

export interface VirtualizedTableProps extends TableContentProps {
  /** Classes for the HeroUI table root. */
  className?: string;
  /** HeroUI visual variant of the table root. */
  variant?: TableRootProps['variant'];
  /** Classes for the scrollable grid element (the virtualized table itself). */
  contentClassName?: string;
  /** Props for the horizontal scroll region wrapping the grid. */
  scrollContainerProps?: ScrollContainerProps;
  /** Maximum height of the scroll viewport. Rows beyond it are virtualized. */
  maxHeight?: number | string;
  /** Estimated row height in px, used until a row has been measured. */
  estimatedRowHeight?: number;
  /** Re-measure rows when their content size changes. */
  shouldObserveItemSize?: boolean;
  /** DOM id of the grid element; React Aria forwards it to the grid itself. */
  id?: string;
  children: ReactNode;
}

/**
 * Table wrapper that renders every table through React Aria's virtualizer.
 *
 * Rows outside the scroll viewport are not mounted, the header stays pinned
 * while scrolling, and row heights are measured so variable content keeps its
 * own height. Pages keep owning their columns, cells and data; this component
 * only owns the virtualized scroll container.
 */
export function VirtualizedTable({
  className,
  variant,
  contentClassName,
  scrollContainerProps,
  maxHeight = DEFAULT_MAX_HEIGHT,
  estimatedRowHeight = DEFAULT_ESTIMATED_ROW_HEIGHT,
  shouldObserveItemSize = true,
  children,
  style,
  'aria-label': ariaLabel,
  ...contentProps
}: VirtualizedTableProps) {
  const layoutOptions = useMemo(() => ({ estimatedRowHeight }), [estimatedRowHeight]);
  const gridStyle = useMemo<CSSProperties>(
    () => ({ maxHeight, overflow: 'auto', ...style }),
    [maxHeight, style],
  );
  const { className: scrollClassName, ...scrollRest } = scrollContainerProps ?? {};
  const scrollRef = useRef<HTMLDivElement>(null);
  // The grid can be much wider than what the user sees; the empty state needs the visible width
  // to centre its text inside the scroll region instead of the middle of the whole grid.
  useEffect(() => {
    const scroller = scrollRef.current;
    if (!scroller || typeof ResizeObserver === 'undefined') return;
    const publish = () => scroller.style.setProperty('--erp-scroll-width', `${scroller.clientWidth}px`);
    publish();
    const observer = new ResizeObserver(publish);
    observer.observe(scroller);
    return () => { observer.disconnect(); scroller.style.removeProperty('--erp-scroll-width'); };
  }, []);

  return (
    <Table variant={variant} className={className} data-erp-virtual-table="">
      <Table.ScrollContainer
        ref={scrollRef}
        className={scrollClassName ?? 'erp-table-scroll'}
        role="region"
        aria-label={ariaLabel ? `${ariaLabel}横向滚动区域` : undefined}
        tabIndex={0}
        {...scrollRest}
      >
        <Virtualizer
          layout={TableLayout}
          layoutOptions={layoutOptions}
          shouldObserveItemSize={shouldObserveItemSize}
        >
          <Table.Content
            {...contentProps}
            aria-label={ariaLabel}
            className={contentClassName}
            style={gridStyle}
          >
            {children}
          </Table.Content>
        </Virtualizer>
      </Table.ScrollContainer>
    </Table>
  );
}

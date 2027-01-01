import { Card, Skeleton } from '@heroui/react';

/** Fixed 10-column shape of the comparison skeleton placeholder grid. */
const SKELETON_COLUMNS = ['col-1', 'col-2', 'col-3', 'col-4', 'col-5', 'col-6', 'col-7', 'col-8', 'col-9', 'col-10'];

/** Page shapes composed from the installed HeroUI 3.2.6 Skeleton (MIT).
 * https://heroui.com/en/docs/react/components/skeleton
 * Decorative only; the owning request announces progress through its toast.
 */
export function ComparisonSkeleton({ rowCount = 4, isLoading = true }: { rowCount?: number; isLoading?: boolean }) {
  const animationType = isLoading ? 'shimmer' : 'none';
  const rowKeys = Array.from({ length: rowCount + 1 }, (_, row) => (row === 0 ? 'row-head' : `row-${row}`));
  return <div aria-hidden="true" data-comparison-skeleton className="grid min-w-0 gap-3">
    <div className="max-w-full overflow-x-auto rounded-lg border border-default">
      <div className="min-w-[960px]">
        {rowKeys.map((key, row) => <div key={key}
          className={`grid grid-cols-10 gap-4 px-3 py-2 ${row === 0 ? 'bg-default/40' : 'border-t border-default'}`}>
          {SKELETON_COLUMNS.map((column) => <Skeleton key={column} animationType={animationType}
            className="h-4 w-full motion-reduce:after:animate-none" />)}
        </div>)}
      </div>
    </div>
  </div>;
}

export function CockpitSkeleton() {
  return <div aria-hidden="true" data-cockpit-skeleton className="grid min-w-0 gap-6">
    {['利润趋势', 'ROI 趋势'].map(title => <Card key={title}>
      <Card.Header>
        <Card.Title render={props => <h2 {...props} />} className="text-base font-semibold">{title}</Card.Title>
        <Skeleton className="h-5 w-3/4 motion-reduce:after:animate-none" />
      </Card.Header>
      <Card.Content><Skeleton className="h-[300px] w-full motion-reduce:after:animate-none" /></Card.Content>
    </Card>)}
  </div>;
}

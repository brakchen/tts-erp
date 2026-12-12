import { Card, Skeleton } from '@heroui/react';

/** Page shapes composed from the installed HeroUI 3.2.6 Skeleton (MIT).
 * https://heroui.com/en/docs/react/components/skeleton
 * Decorative only; the owning request announces progress through its toast.
 */
export function ComparisonSkeleton({ rowCount = 4, isLoading = true }: { rowCount?: number; isLoading?: boolean }) {
  const animationType = isLoading ? 'shimmer' : 'none';
  return <div aria-hidden="true" data-comparison-skeleton className="grid min-w-0 gap-3">
    <div className="max-w-full overflow-x-auto rounded-lg border border-default">
      <div className="min-w-[960px]">
        {Array.from({ length: rowCount + 1 }, (_, row) => <div key={row}
          className={`grid grid-cols-10 gap-4 px-3 py-2 ${row === 0 ? 'bg-default/40' : 'border-t border-default'}`}>
          {Array.from({ length: 10 }, (_, column) => <Skeleton key={column} animationType={animationType}
            className="h-4 w-full motion-reduce:after:animate-none" />)}
        </div>)}
      </div>
    </div>
  </div>;
}

export function CockpitSkeleton() {
  return <div aria-hidden="true" data-cockpit-skeleton className="grid min-w-0 gap-6">
    {['每日趋势', '四个 ROI 每日趋势'].map(title => <Card key={title}>
      <Card.Header>
        <Card.Title render={props => <h2 {...props} />} className="text-base font-semibold">{title}</Card.Title>
        <Skeleton className="h-5 w-3/4 motion-reduce:after:animate-none" />
      </Card.Header>
      <Card.Content><Skeleton className="h-[300px] w-full motion-reduce:after:animate-none" /></Card.Content>
    </Card>)}
  </div>;
}

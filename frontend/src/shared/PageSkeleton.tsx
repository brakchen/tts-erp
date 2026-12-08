import { useEffect } from 'react';

/** Shared loading placeholder for the lazy page boundary.
 *
 * Presentation only: no request, no business rule and no page-specific branch.
 * The shape mirrors a typical page (title area, metric blocks, table) so the
 * Suspense fallback reads as the incoming page instead of one spinner line.
 * The loading state is announced by the persistent status region that the
 * caller keeps outside Suspense: a busy live region here would be deferred and
 * then removed with the fallback before assistive technology announces it.
 */
export default function PageSkeleton({ onPending }: { onPending?: (pending: boolean) => void } = {}) {
  useEffect(() => {
    onPending?.(true);
    return () => { onPending?.(false); };
  }, [onPending]);

  return <div className="erp-page" data-page-skeleton>
    <section className="erp-intro" aria-hidden="true">
      <div className="erp-skeleton-intro">
        <span className="erp-skeleton erp-skeleton-eyebrow" />
        <span className="erp-skeleton erp-skeleton-title" />
        <span className="erp-skeleton erp-skeleton-line" />
      </div>
    </section>
    <div className="erp-skeleton-metrics" aria-hidden="true">
      {[0, 1, 2].map((index) => <div className="erp-metric" key={index}>
        <span className="erp-skeleton erp-skeleton-label" />
        <span className="erp-skeleton erp-skeleton-value" />
      </div>)}
    </div>
    <div className="erp-table" aria-hidden="true">
      <div className="erp-skeleton-row erp-skeleton-row-head">
        {[0, 1, 2, 3].map((column) => <span className="erp-skeleton erp-skeleton-cell" key={column} />)}
      </div>
      {[0, 1, 2, 3, 4].map((row) => <div className="erp-skeleton-row" key={row}>
        {[0, 1, 2, 3].map((column) => <span className="erp-skeleton erp-skeleton-cell" key={column} />)}
      </div>)}
    </div>
  </div>;
}

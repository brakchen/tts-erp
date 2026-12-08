/** Shared loading placeholder for the lazy page boundary.
 *
 * Presentation only: no request, no business rule and no page-specific branch.
 * The shape mirrors a typical page (title area, metric blocks, table) so the
 * Suspense fallback reads as the incoming page instead of one spinner line.
 * The loading state is carried by the status role and its accessible name,
 * never by colour or motion alone; no visible loading sentence is rendered.
 */
export default function PageSkeleton() {
  return <div className="erp-page" role="status" aria-busy="true" aria-label="页面加载中" data-page-skeleton>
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

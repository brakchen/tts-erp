// Grid placeholder shown while a media list loads its first page.
// Local to this page: the shared skeleton keeps its own layout contract.
export default function MediaSkeleton({ label, count = 6 }: { label: string; count?: number }) {
  return <div className="media-grid media-skeleton" role="status" aria-label={label} data-media-skeleton>
    {Array.from({ length: count }, (_, index) => <div key={index} className="media-skeleton-card" aria-hidden="true">
      <div className="media-skeleton-cover" />
      <div className="media-skeleton-line" />
      <div className="media-skeleton-line media-skeleton-short" />
    </div>)}
  </div>;
}

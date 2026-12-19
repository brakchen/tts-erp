import { useEffect, useId, useState, type CSSProperties } from 'react';
import { coverageHint, type displayForecastQuality } from '../../shared/forecast-quality';
import { ensureNativeHintSupport } from './native-hint';

type DisplayedQuality = NonNullable<ReturnType<typeof displayForecastQuality>>;

export function ForecastCoverageHint({ quality }: { quality: DisplayedQuality }) {
  const id = useId();
  const hintId = `spu-coverage-${id}`;
  const anchorName = `--spu-coverage-${id.replace(/:/g, '')}`;
  const [open, setOpen] = useState(false);
  useEffect(() => { void ensureNativeHintSupport(); }, []);
  const lines = [quality.detail, quality.estimated, quality.missing].filter(Boolean);
  return <>
    <button type="button" className="erp-forecast-coverage-trigger"
      aria-label={`预测净利覆盖情况：${lines.join('；')}`} aria-expanded={open}
      {...{ interestfor: hintId, popoverTarget: hintId, popoverTargetAction: 'show' } as Record<string, string>}
      style={{ anchorName } as CSSProperties}>
      <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
        <path d="M8 2.3 14.3 13H1.7L8 2.3Z" strokeLinejoin="round" />
        <path d="M8 6.3v3.1M8 11.2v.2" strokeLinecap="round" />
      </svg>
    </button>
    <div id={hintId} role="tooltip" className="erp-forecast-coverage-hint"
      {...{ popover: 'hint' } as Record<string, string>}
      style={{ positionAnchor: anchorName } as CSSProperties}
      onToggle={event => setOpen((event.nativeEvent as ToggleEvent).newState === 'open')}>
      <strong>预测净利覆盖情况</strong>
      {lines.map(line => <span key={line} className={line === quality.missing ? 'font-semibold text-danger' : undefined}>{line}</span>)}
      <span className="text-muted">{coverageHint}</span>
    </div>
  </>;
}

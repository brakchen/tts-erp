/** Chart colors follow the console theme; fallbacks keep tests deterministic. */
export interface ChartColors {
  accent: string;
  muted: string;
  rule: string;
}

function token(name: string, fallback: string): string {
  if (typeof window === 'undefined') return fallback;
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return value || fallback;
}

export function chartColors(): ChartColors {
  return {
    accent: token('--accent', '#2563eb'),
    muted: token('--muted', '#64748b'),
    rule: token('--rule', '#e2e8f0'),
  };
}

/**
 * Series palette shared by the console charts, so the cockpit trend card, the ROI
 * card and any other chart cannot drift apart. The first tone is the theme
 * accent; the rest are fixed to keep the original series colors stable when
 * adding a forecast.
 */
export function chartSeriesColors(): string[] {
  const colors = chartColors();
  return [colors.accent, '#8b5cf6', '#f59e0b', '#10b981', '#e11d48'];
}

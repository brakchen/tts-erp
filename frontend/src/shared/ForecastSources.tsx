import { displayForecastQuality, type ForecastQuality } from './forecast-quality';
import { formatReportingTimestamp } from './reporting-time';

interface Sources {
  cutoff: string | null;
  basis: 'intraday' | 'daily' | 'missing';
  stale: boolean;
  ads?: { latest: string | null; oldest: string | null; missing: number; stale: number };
}

export function forecastSourceDetails(value: unknown, quality?: ForecastQuality) {
  const sources = value && typeof value === 'object' ? value as Sources : undefined;
  const { basis, cutoff, stale, ads } = sources ?? {};
  const time = (stamp: string) => formatReportingTimestamp(stamp).slice(0, 16);
  const coverage = displayForecastQuality(quality);
  const warnings = [
    stale && '盘中预测已超过 90 分钟未更新',
    ads?.missing && ads.missing + ' 家店今日尚无完整广告采集，零值不代表零消耗',
    ads?.stale && ads.stale + ' 家店广告采集已超过 90 分钟',
    ads && basis !== 'intraday' && '今日盘中预测暂缺',
    coverage?.missing,
  ].filter(Boolean);
  const batch = basis === 'intraday' ? 'V15 盘中预测' : basis === 'daily' ? 'V15 昨日收盘' : '暂无 V15 批次';
  const forecast = sources ? [batch, cutoff && time(cutoff)].filter(Boolean).join(' ') : '';
  const advertising = ads?.latest ? `广告最近采集 ${time(ads.latest)}${ads.oldest && ads.oldest !== ads.latest ? `（最早 ${time(ads.oldest)}）` : ''}` : '';
  return { forecast, advertising, coverage, warnings: warnings.join(' · ') };
}

export function ForecastSources({ value, quality }: { value: unknown; quality?: ForecastQuality }) {
  if (!value || typeof value !== 'object') return null;
  const { forecast, advertising, coverage, warnings } = forecastSourceDetails(value, quality);
  return <section aria-label="预测与广告更新情况" className="grid gap-1 text-sm">
    <div className="flex flex-wrap gap-x-4 gap-y-1 text-muted">
      <span>{forecast}</span>
      {coverage && <span>{coverage.detail} · 补估 {quality?.estimated_count} 单</span>}
      {advertising && <span>{advertising}</span>}
      <span>越南时间</span>
    </div>
    {warnings && <p className="font-medium text-danger">{warnings}</p>}
  </section>;
}

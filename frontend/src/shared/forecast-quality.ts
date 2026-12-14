/** Order-level coverage is computed by the server before grouping or pagination. */
export interface ForecastQuality {
  total_count: number;
  covered_count: number;
  estimated_count: number;
  missing_count: number;
  coverage_rate: string | null;
}

export function decodeForecastQuality(value: unknown): ForecastQuality | undefined {
  if (value == null) return undefined;
  const quality = value as ForecastQuality;
  const counts = [quality.total_count, quality.covered_count, quality.estimated_count, quality.missing_count];
  if (!counts.every(count => Number.isSafeInteger(count) && count >= 0)
    || (quality.coverage_rate !== null && (typeof quality.coverage_rate !== 'string'
      || !/^(?:0(?:\.\d+)?|1(?:\.0+)?)$/.test(quality.coverage_rate)))) {
    throw new Error('预测净利覆盖数据格式不符合约定');
  }
  return quality;
}

export const coverageHint = '覆盖率指已核算或有 V15 盘中或正式预测的订单占比，含取消单。补估计入利润，缺失订单不计入。';
const percent = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 2, minimumFractionDigits: 2 });

export function displayForecastQuality(quality: ForecastQuality | undefined) {
  if (!quality?.total_count) return undefined;
  // Intl accepts exact decimal strings even though the ES2022 typings omit this overload.
  const format = percent.format as (rate: string | number | bigint) => string;
  const rate = quality.coverage_rate === null ? '—' : format(quality.coverage_rate);
  const coverage = `覆盖 ${rate}`;
  const estimated = quality.estimated_count ? `补估 ${quality.estimated_count} 单` : '';
  const missing = quality.missing_count
    ? `${quality.missing_count === quality.total_count ? '无法估值' : '部分汇总'} · ${quality.missing_count} 单未计入`
    : '';
  const detail = `${coverage}（${quality.covered_count}/${quality.total_count} 单，含取消）`;
  return { coverage, estimated, missing, detail };
}

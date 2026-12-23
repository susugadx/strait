import { formatComparisonPercent, type ComparisonMetric, type Fraction, type PeriodCount, type PeriodRate } from './file-comparison.ts';

const metricNames = { clicks: 'クリック数', impressions: '検索の表示回数', views: 'ページ閲覧数', ctr: 'クリック率（CTR）' };
const countReasons: Record<Extract<PeriodCount, { kind: 'pending' }>['reasons'][number], string> = {
  'no-day': '日付の行なし',
  'no-metric': '総計行なし',
  missing: '欠測',
  provisional: '暫定',
};
const rateReasons: Record<Extract<PeriodRate, { kind: 'pending' }>['reason'], string> = {
  incomplete: 'クリック数と表示回数の確定値が不足',
  'zero-impressions': '期間の表示回数が0',
  'clicks-without-impressions': '表示0でクリックのある日を含む',
};
const numbers = new Intl.NumberFormat('ja-JP');

type Reading = { value: Fraction; text: string } | { value: null; text: string };

function countReading(value: PeriodCount, metric: 'clicks' | 'impressions' | 'views'): Reading {
  if (value.kind === 'confirmed') {
    return { value: { numerator: value.value, denominator: 1n }, text: numbers.format(value.value) + ' 件' };
  }
  const reasons = value.reasons.map(reason => reason === 'no-metric' && metric === 'impressions'
    ? '表示回数の列なし' : countReasons[reason]);
  return { value: null, text: '保留（' + reasons.join('・') + '）' };
}

function rateReading(value: PeriodRate): Reading {
  return value.kind === 'confirmed' ? { value: value.value, text: formatComparisonPercent(value.value) + '%' }
    : { value: null, text: '保留（' + rateReasons[value.reason] + '）' };
}

function barWidths(before: Fraction, after: Fraction): [number, number] {
  const first = before.numerator * after.denominator;
  const second = after.numerator * before.denominator;
  const max = first > second ? first : second;
  if (max === 0n) return [0, 0];
  // 変換後の整数は0〜1000に収まる。描画幅だけを小数第1位までに丸める。
  const width = (value: bigint) => value === 0n ? 0 : Math.max(0.1, Number((value * 1000n + max / 2n) / max) / 10);
  return [width(first), width(second)];
}

function signedCount(delta: bigint): string {
  if (delta > 0n) return '+' + numbers.format(delta);
  if (delta < 0n) return '−' + numbers.format(-delta);
  return '0';
}

export function presentFileMetric(comparison: ComparisonMetric) {
  const { metric, delta } = comparison;
  const before = metric === 'ctr' ? rateReading(comparison.before) : countReading(comparison.before, metric);
  const after = metric === 'ctr' ? rateReading(comparison.after) : countReading(comparison.after, metric);
  const widths = before.value !== null && after.value !== null ? barWidths(before.value, after.value) : null;
  const change = delta === null ? '保留' : typeof delta === 'bigint'
    ? signedCount(delta) + ' 件' : formatComparisonPercent(delta, true) + ' ポイント';

  const relative = metric === 'clicks' || metric === 'views'
    ? comparison.relative !== null ? formatComparisonPercent(comparison.relative, true) + '%'
      : before.value?.numerator === 0n ? '保留（前期0件）' : '保留'
    : null;
  return { label: metricNames[metric], before: before.text, after: after.text, widths, change, relative };
}

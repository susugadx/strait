import { adjacentFileDay, isFileDayInPeriod, type FileDay, type FileReportResult } from './file-report.ts';

interface Period {
  start: string;
  end: string;
}

export interface ComparisonPeriods {
  before: Period;
  after: Period;
}

export type ComparisonIssue = 'too-short' | 'invalid-day' | 'reversed' | 'overlap' | 'different-length';

export interface Fraction {
  numerator: bigint;
  denominator: bigint;
}

type CountPending = 'no-day' | 'no-metric' | 'missing' | 'provisional';
type DayCount = { kind: 'confirmed'; value: bigint } | { kind: CountPending };
export type PeriodCount = { kind: 'confirmed'; value: bigint } | { kind: 'pending'; reasons: CountPending[] };

type RatePending = 'incomplete' | 'zero-impressions' | 'clicks-without-impressions';
export type PeriodRate = { kind: 'confirmed'; value: Fraction } | { kind: 'pending'; reason: RatePending };

type CountMetric = 'clicks' | 'impressions' | 'views';
export type ComparisonMetric =
  | { metric: CountMetric; before: PeriodCount; after: PeriodCount; delta: bigint | null; relative: Fraction | null }
  | { metric: 'ctr'; before: PeriodRate; after: PeriodRate; delta: Fraction | null };

type Comparison =
  | { kind: 'invalid'; issue: ComparisonIssue }
  | { kind: 'ready'; beforeDays: string[]; afterDays: string[]; metrics: ComparisonMetric[] };

type Report = FileReportResult['report'];

export function initialComparisonPeriods({ report }: FileReportResult): ComparisonPeriods | null {
  const next = adjacentFileDay(report, report.period_start, 1);
  if (next === undefined) return null;
  return {
    before: { start: report.period_start, end: report.period_start },
    after: { start: next, end: next },
  };
}

function utcTime(day: string): number {
  return Date.parse(day + 'T00:00:00Z');
}

function periodIssue(report: Report, { before, after }: ComparisonPeriods): ComparisonIssue | null {
  if (report.period_start === report.period_end) return 'too-short';
  if (![before.start, before.end, after.start, after.end].every(day => isFileDayInPeriod(report, day))) {
    return 'invalid-day';
  }
  if (before.start > before.end || after.start > after.end) return 'reversed';
  if (before.end >= after.start) return 'overlap';
  if (utcTime(before.end) - utcTime(before.start) !== utcTime(after.end) - utcTime(after.start)) {
    return 'different-length';
  }
  return null;
}

function daysIn(report: Report, period: Period): string[] {
  const days: string[] = [];
  for (let day: string | undefined = period.start; day !== undefined && day <= period.end;
    day = adjacentFileDay(report, day, 1)) {
    days.push(day);
  }
  return days;
}

function dayCount(row: FileDay | undefined, field: 'total' | 'impressions'): DayCount {
  if (row === undefined) return { kind: 'no-day' };
  const cell = row[field];
  if (cell === null) return { kind: 'no-metric' };
  if (cell.value === null) return { kind: 'missing' };
  if (cell.finality === 'provisional') return { kind: 'provisional' };
  return { kind: 'confirmed', value: BigInt(cell.value) };
}

function sumPeriod(days: DayCount[]): PeriodCount {
  let total = 0n;
  const reasons = new Set<CountPending>();
  for (const day of days) {
    if (day.kind === 'confirmed') total += day.value;
    else reasons.add(day.kind);
  }
  return reasons.size === 0 ? { kind: 'confirmed', value: total } : { kind: 'pending', reasons: [...reasons] };
}

function compareCounts(metric: CountMetric, before: PeriodCount, after: PeriodCount): ComparisonMetric {
  const delta = before.kind === 'confirmed' && after.kind === 'confirmed' ? after.value - before.value : null;
  const relative = metric !== 'impressions' && delta !== null && before.kind === 'confirmed' && before.value > 0n
    ? { numerator: delta, denominator: before.value } : null;
  return { metric, before, after, delta, relative };
}

function rateFor(count: PeriodCount, impressions: PeriodCount, days: DayCount[], shownDays: DayCount[]): PeriodRate {
  if (count.kind === 'pending' || impressions.kind === 'pending') return { kind: 'pending', reason: 'incomplete' };
  if (days.some((day, index) => {
    const shown = shownDays[index];
    return day.kind === 'confirmed' && day.value > 0n && shown.kind === 'confirmed' && shown.value === 0n;
  })) {
    return { kind: 'pending', reason: 'clicks-without-impressions' };
  }
  if (impressions.value === 0n) return { kind: 'pending', reason: 'zero-impressions' };
  return { kind: 'confirmed', value: { numerator: count.value, denominator: impressions.value } };
}

function compareRates(before: PeriodRate, after: PeriodRate): ComparisonMetric {
  if (before.kind === 'pending' || after.kind === 'pending') return { metric: 'ctr', before, after, delta: null };
  const first = before.value;
  const second = after.value;
  const delta = {
    numerator: second.numerator * first.denominator - first.numerator * second.denominator,
    denominator: first.denominator * second.denominator,
  };
  return { metric: 'ctr', before, after, delta };
}

export function compareFileReport(result: FileReportResult, periods: ComparisonPeriods): Comparison {
  const { report } = result;
  const issue = periodIssue(report, periods);
  if (issue !== null) return { kind: 'invalid', issue };

  const beforeDays = daysIn(report, periods.before);
  const afterDays = daysIn(report, periods.after);
  const daysByDate = new Map(report.days.map(row => [row.day, row]));
  const firstRows = beforeDays.map(day => daysByDate.get(day));
  const secondRows = afterDays.map(day => daysByDate.get(day));
  const firstCounts = firstRows.map(row => dayCount(row, 'total'));
  const secondCounts = secondRows.map(row => dayCount(row, 'total'));
  const first = sumPeriod(firstCounts);
  const second = sumPeriod(secondCounts);

  if (report.medium === 'ga4') {
    return { kind: 'ready', beforeDays, afterDays, metrics: [compareCounts('views', first, second)] };
  }
  const firstShownDays = firstRows.map(row => dayCount(row, 'impressions'));
  const secondShownDays = secondRows.map(row => dayCount(row, 'impressions'));
  const firstShown = sumPeriod(firstShownDays);
  const secondShown = sumPeriod(secondShownDays);
  return { kind: 'ready', beforeDays, afterDays, metrics: [
    compareCounts('clicks', first, second),
    compareCounts('impressions', firstShown, secondShown),
    compareRates(rateFor(first, firstShown, firstCounts, firstShownDays),
      rateFor(second, secondShown, secondCounts, secondShownDays)),
  ] };
}

type DetailCell = FileDay['details'][number]['cell'];
type DetailSide = Map<string, DetailCell>;
type DetailReason = 'no-day' | 'no-detail' | 'missing' | 'provisional';
type DetailCount = { kind: 'confirmed'; value: bigint } | { kind: 'pending'; reasons: DetailReason[] };

export interface DetailChange {
  label: string;
  before: DetailCount;
  after: DetailCount;
  delta: bigint | null;
  cellAt: (date: string) => DetailCell | 'no-day' | 'no-detail';
}

function detailCount(cells: DetailSide, available: number, expected: number): DetailCount {
  const reasons = new Set<DetailReason>();
  if (available < expected) reasons.add('no-day');
  if (cells.size < available) reasons.add('no-detail');
  let total = 0n;
  for (const cell of cells.values()) {
    if (cell.value === null) reasons.add('missing');
    else if (cell.finality === 'provisional') reasons.add('provisional');
    else total += BigInt(cell.value);
  }
  return reasons.size ? { kind: 'pending', reasons: [...reasons] } : { kind: 'confirmed', value: total };
}

// 全日×全明細名の表を作らず、選んだ日付の実在する行だけを保持する。
export function compareFileDetails({ report }: FileReportResult,
  { beforeDays, afterDays }: Extract<Comparison, { kind: 'ready' }>): DetailChange[] {
  const byDay = new Map(report.days.map(day => [day.day, day]));
  const selected = new Set([...beforeDays, ...afterDays]);
  const groups = new Map<string, { before: DetailSide; after: DetailSide }>();

  function collect(days: string[], side: 'before' | 'after') {
    let available = 0;
    for (const date of days) {
      const row = byDay.get(date);
      if (!row) continue;
      available++;
      for (const { label, cell } of row.details) {
        let group = groups.get(label);
        if (!group) {
          group = { before: new Map(), after: new Map() };
          groups.set(label, group);
        }
        group[side].set(date, cell);
      }
    }
    return available;
  }

  const first = collect(beforeDays, 'before');
  const second = collect(afterDays, 'after');
  return Array.from(groups, ([label, group]) => {
    const before = detailCount(group.before, first, beforeDays.length);
    const after = detailCount(group.after, second, afterDays.length);
    const delta = before.kind === 'confirmed' && after.kind === 'confirmed' ? after.value - before.value : null;
    return {
      label, before, after, delta,
      cellAt: date => {
        if (!selected.has(date)) throw new RangeError('比較期間外の日付です');
        return group.before.get(date) ?? group.after.get(date) ?? (byDay.has(date) ? 'no-detail' : 'no-day');
      },
    };
  });
}

export type DetailOrder = 'decline' | 'growth' | 'name';

export function orderedDetails(changes: DetailChange[], filter: string, order: DetailOrder) {
  return changes.filter(row => row.label.includes(filter)).sort((a, b) => {
    if (order !== 'name' && a.delta !== b.delta) {
      if (a.delta === null) return 1;
      if (b.delta === null) return -1;
      return (a.delta < b.delta ? -1 : 1) * (order === 'growth' ? -1 : 1);
    }
    return a.label < b.label ? -1 : a.label > b.label ? 1 : 0;
  });
}

const numbers = new Intl.NumberFormat('ja-JP');

// 比率を100倍して小数第2位まで表示する。比較結果の分子・分母には触れない。
export function formatComparisonPercent({ numerator, denominator }: Fraction, signed = false): string {
  const magnitude = numerator < 0n ? -numerator : numerator;
  const rounded = (magnitude * 10_000n + denominator / 2n) / denominator;
  const sign = rounded === 0n ? '' : numerator < 0n ? '−' : signed ? '+' : '';
  const decimals = String(rounded % 100n).padStart(2, '0').replace(/0+$/, '');
  const integral = numbers.format(rounded / 100n);
  return sign + integral + (decimals === '' ? '' : '.' + decimals);
}

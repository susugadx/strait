import type { Scope } from './contract.ts';
import { compareFileReport, type ComparisonMetric, type ComparisonPeriods,
  type PeriodCount, type PeriodRate } from './file-comparison.ts';
import type { FileDay, FileMedium, FileReportResult } from './file-report.ts';
import { csvLine, formulaCandidate } from './report-rows.ts';

type Phase = keyof ComparisonPeriods;
type Metric = ComparisonMetric['metric'];
type ReadyComparison = Extract<ReturnType<typeof compareFileReport>, { kind: 'ready' }>;

export interface FilePeriodRow {
  readonly kind: 'period-total' | 'day-total' | 'detail';
  readonly phase: Phase;
  readonly metric: Metric;
  readonly day: string | null;
  readonly label: string | null;
  readonly state: 'confirmed' | 'provisional' | 'missing' | 'no-day' | 'no-metric' | 'pending';
  readonly value: string | null;
  readonly numerator: string | null;
  readonly denominator: string | null;
  readonly reasons: readonly string[];
}

export interface FilePeriodRows {
  readonly scope: Readonly<Scope<'acquisition'>>;
  readonly sourceId: string;
  readonly sourceRevision: number;
  readonly medium: FileMedium;
  readonly propertyId: string;
  readonly region: FileReportResult['report']['region'];
  readonly acquiredAt: string;
  readonly availableAt: string;
  readonly periods: ComparisonPeriods;
  readonly comparison: ReadyComparison;
  readonly rows: readonly FilePeriodRow[];
  readonly totalCount: number;
  readonly detailCount: number;
}

type RowValue = Pick<FilePeriodRow, 'state' | 'value' | 'numerator' | 'denominator' | 'reasons'>;
const emptyValue = { value: null, numerator: null, denominator: null, reasons: [] } as const;
const phases = ['before', 'after'] as const;

function periodValue(result: PeriodCount | PeriodRate): RowValue {
  if (result.kind === 'pending') {
    return { ...emptyValue, state: result.kind, reasons: 'reasons' in result ? result.reasons : [result.reason] };
  }
  const { value } = result;
  return typeof value === 'bigint'
    ? { ...emptyValue, state: result.kind, value: String(value) }
    : { ...emptyValue, state: result.kind, numerator: String(value.numerator), denominator: String(value.denominator) };
}

function dayValue(cell: FileDay['total'] | undefined): RowValue {
  if (cell === undefined) return { ...emptyValue, state: 'no-day' };
  if (cell === null) return { ...emptyValue, state: 'no-metric' };
  if (cell.value === null) return { ...emptyValue, state: 'missing' };
  return { ...emptyValue, state: cell.finality === 'final' ? 'confirmed' : 'provisional', value: cell.value };
}

export function selectFilePeriodRows(result: FileReportResult, periods: ComparisonPeriods,
  scope: Scope<'acquisition'>): FilePeriodRows | undefined {
  if (scope.purpose !== 'acquisition') return;
  const comparison = compareFileReport(result, periods);
  if (comparison.kind === 'invalid') return;

  const { report } = result;
  const daysByDate = new Map(report.days.map(row => [row.day, row]));
  const primary = report.medium === 'search_console' ? 'clicks' : 'views';
  const dailyMetrics = comparison.metrics.filter(item => item.metric !== 'ctr');
  const rows: FilePeriodRow[] = [];
  let detailCount = 0;
  for (const phase of phases) {
    for (const metric of comparison.metrics) {
      rows.push({ kind: 'period-total', phase, metric: metric.metric, day: null, label: null,
        ...periodValue(metric[phase]) });
    }
    const dates = phase === 'before' ? comparison.beforeDays : comparison.afterDays;
    for (const day of dates) {
      const fileDay = daysByDate.get(day);
      for (const { metric } of dailyMetrics) {
        const cell = metric === 'impressions' ? fileDay?.impressions : fileDay?.total;
        rows.push({ kind: 'day-total', phase, metric, day, label: null, ...dayValue(cell) });
      }
      for (const { label, cell } of fileDay?.details ?? []) {
        rows.push({ kind: 'detail', phase, metric: primary, day, label, ...dayValue(cell) });
        detailCount++;
      }
    }
  }
  return {
    scope: { business_id: scope.business_id, purpose: scope.purpose, work_id: scope.work_id },
    sourceId: report.source_id, sourceRevision: report.revision, medium: report.medium, propertyId: report.property_id,
    region: report.region, acquiredAt: result.acquired_at, availableAt: result.available_at,
    periods: {
      before: { start: periods.before.start, end: periods.before.end },
      after: { start: periods.after.start, end: periods.after.end },
    },
    comparison, rows, totalCount: rows.length, detailCount,
  };
}

const csvHeader = [
  '事業ID', '目的', '仕事ID', '媒体', '出典ID', '出典版', '対象', '地域', '取得日時（UTC）', '利用開始日時（UTC）',
  '時期', '開始日（UTC・含む）', '終了日（UTC・含む）', '日付（UTC）', '行種別', '指標', '明細名',
  '状態', '理由', '値', '率の分子', '率の分母',
];
const phaseLabel = { before: '前期', after: '後期' };
const kindLabel = { 'period-total': '期間総計', 'day-total': '日別総計', detail: '明細' };
const metricLabel = { clicks: 'クリック数', impressions: '検索の表示回数', views: 'ページ閲覧数', ctr: 'クリック率' };

export function filePeriodCsv(selection: FilePeriodRows): string | undefined {
  const { scope, medium, sourceId, sourceRevision, propertyId, region, acquiredAt, availableAt, periods, rows } = selection;
  const identity = [scope.business_id, scope.purpose, scope.work_id, medium, sourceId, String(sourceRevision),
    propertyId, region, acquiredAt, availableAt];
  if (identity.some(formulaCandidate)) return;

  const lines = [csvLine(csvHeader)];
  for (const row of rows) {
    const period = periods[row.phase];
    const values = [phaseLabel[row.phase], period.start, period.end, row.day ?? '', kindLabel[row.kind],
      metricLabel[row.metric], row.label ?? '', row.state, row.reasons.join('|'), row.value ?? '',
      row.numerator ?? '', row.denominator ?? ''];
    if (values.some(formulaCandidate)) return;
    lines.push(csvLine([...identity, ...values]));
  }
  return lines.join('\r\n') + '\r\n';
}

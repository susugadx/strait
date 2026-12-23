import type { Scope, Version } from './contract.ts';
import { sameVersion } from './model.ts';
import { versionRef, type SheetPurpose, type SheetWork } from './sheet.ts';

const phases = ['before', 'after'] as const;
const metrics = ['events', 'receptions'] as const;
type Phase = typeof phases[number];
type Metric = typeof metrics[number];
export type ReportCell = `${Phase}.${Metric}`;

const cells = phases.flatMap((phase, index) => metrics.map(metric => ({
  id: `${phase}.${metric}` as const, phase, metric, index,
})));
export const reportCells: readonly ReportCell[] = cells.map(cell => cell.id);

export interface ReportSelection {
  scope: Scope<SheetPurpose>;
  version: Version;
  cells: readonly ReportCell[];
}

export type ReportRow = Readonly<{
  cell: ReportCell;
  phase: Phase;
  metric: Metric;
  definition: string;
  subjectId: string;
  startAt: string;
  endBefore: string;
  utcOffset: string;
  sourceId: string;
  sourceRevision: number;
  locator: string;
  acquiredAt: string;
  publishedAt: string | null;
  usageTerms: string;
  unit: '件';
} & ({ state: 'measured'; value: string } | { state: 'not_acquired'; value: null })>;

export interface ReportRows {
  readonly scope: Readonly<Scope<'client_operations'>>;
  readonly version: Readonly<Version>;
  readonly rows: readonly ReportRow[];
  readonly selectedCount: number;
  readonly totalCount: number;
}

export function comparisonRows(refs: SheetWork['latest'] | undefined): ReportRow[] | undefined {
  if (!refs?.comparison || refs.evidence.length !== phases.length
    || refs.content.length !== phases.length) return;

  return cells.map(({ id, phase, metric, index }) => {
    const observation = refs.content[index];
    const evidence = refs.evidence[index];
    const { start_at, end_at, time_zone } = observation.period;
    const count = observation[metric];
    return {
      cell: id, phase, metric,
      definition: metric === 'events' ? observation.event_definition : observation.reception_definition,
      subjectId: observation.subject_id,
      startAt: start_at, endBefore: end_at, utcOffset: time_zone,
      sourceId: evidence.source.source_id, sourceRevision: evidence.source.revision, locator: evidence.locator,
      acquiredAt: evidence.acquired_at, publishedAt: evidence.published_at, usageTerms: evidence.usage_terms,
      unit: observation.unit,
      ...(count.state === 'measured' ? { state: count.state, value: count.value } : { state: count.state, value: null }),
    };
  });
}

export function selectReportRows(work: SheetWork, selection: ReportSelection): ReportRows | undefined {
  const { scope, version } = selection;
  if (scope.purpose !== 'client_operations' || work.scope.purpose !== scope.purpose
    || work.scope.business_id !== scope.business_id || work.scope.work_id !== scope.work_id) return;

  const saved = work.drafts.find(item => sameVersion(item, version));
  if (!saved) return;
  const all = comparisonRows(saved.references);
  if (!all) return;
  const selected = new Set(selection.cells);
  const rows = all.filter(row => selected.has(row.cell));
  if (!rows.length || rows.length !== selection.cells.length) return;

  return {
    scope: { business_id: scope.business_id, purpose: scope.purpose, work_id: scope.work_id },
    version: versionRef(saved),
    rows, selectedCount: rows.length, totalCount: cells.length,
  };
}

const csvHeader = [
  '事業ID', '目的', '仕事ID', '報告ID', '報告版', '対象ID',
  '時期', '指標', '指標定義', '開始日時（以上）', '終了日時（未満）', 'UTCオフセット',
  '出典ID', '出典版', '所在', '取得日時', '公開日時', '利用条件', '単位', '状態', '値',
];
export const phaseLabel = { before: '前期', after: '後期' };
export const metricLabel = { events: 'イベント', receptions: '実受付' };

export function formulaCandidate(value: string) {
  // 互換文字を比較用に正規化し、先頭の空白や不可視文字の後にある式の開始も確認する。
  return /^[\p{White_Space}\p{Cc}\p{Cf}]*(?:[=+\-@−\t\r\n])/u.test(value.normalize('NFKC'));
}

export function csvLine(values: string[]) {
  return values.map(value => /[",\r\n]/.test(value) ? '"' + value.replaceAll('"', '""') + '"' : value).join(',');
}

export function reportCsv({ scope, version, rows }: ReportRows): string | undefined {
  const lines = [csvLine(csvHeader)];
  for (const row of rows) {
    const values = [
      scope.business_id, scope.purpose, scope.work_id, version.artifact_id, String(version.revision), row.subjectId,
      phaseLabel[row.phase], metricLabel[row.metric], row.definition, row.startAt, row.endBefore, 'UTC' + row.utcOffset,
      row.sourceId, String(row.sourceRevision), row.locator, row.acquiredAt, row.publishedAt ?? '', row.usageTerms,
      row.unit, row.state, row.value ?? '',
    ];
    if (values.some(formulaCandidate)) return;
    lines.push(csvLine(values));
  }
  return lines.join('\r\n') + '\r\n';
}

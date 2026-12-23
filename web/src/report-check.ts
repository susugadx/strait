import { compareTime } from './actions.ts';
import type { Scope } from './contract.ts';
import { isLatest } from './model.ts';
import { comparisonRows, type ReportCell, type ReportRow } from './report-rows.ts';
import {
  resolveSheet, sourceRefs, versionRef,
  type Count, type Edit, type References, type Selection, type SheetPurpose, type SheetWork,
} from './sheet.ts';
import { quantity } from './unit-cost.ts';

interface ReportCheckSelection {
  scope: Scope<SheetPurpose>;
  selection: Selection;
  edit?: Edit;
  cell: ReportCell;
}

function reading(refs: References | null | undefined, cell: ReportCell) {
  const row = comparisonRows(refs)?.find(item => item.cell === cell);
  if (!row) return;
  const receptions = cell === 'after.receptions' && refs?.comparison ? refs.unit_cost?.receptions : undefined;
  const evidence = receptions?.evidence;
  const observation = receptions?.content.observation;
  const detail = evidence && observation ? {
    sourceId: evidence.source.source_id, sourceRevision: evidence.source.revision, locator: evidence.locator,
    acquiredAt: evidence.acquired_at, publishedAt: evidence.published_at, usageTerms: evidence.usage_terms,
    finality: observation.state === 'measured' ? observation.finality : null,
  } : undefined;
  return { row, detail };
}

export type CheckReading = NonNullable<ReturnType<typeof reading>>;

export function reportCheckBasis(work: SheetWork, { scope, selection, edit, cell }: ReportCheckSelection) {
  if (scope.purpose !== 'client_operations' || work.scope.purpose !== scope.purpose
    || work.scope.business_id !== scope.business_id || work.scope.work_id !== scope.work_id) return;

  const { references, saved, available, kind } = resolveSheet(work, selection, edit);
  if (!available || kind !== 'report' || !references || (saved && !isLatest(saved, work.drafts))) return;
  const editor = reading(references, cell);
  if (!editor) return;
  return {
    // 選んだ件数が同じでも、表示していた引用一式が切り替われば照合を中止する。
    citation: sourceRefs(references),
    savedVersion: saved && versionRef(saved),
    editor,
    saved: reading(saved?.references, cell),
    latest: reading(work.latest, cell),
  };
}

export type ReportCheckBasis = NonNullable<ReturnType<typeof reportCheckBasis>>;

export function sameReportBasis(expected: ReportCheckBasis, checked: ReportCheckBasis | undefined) {
  return checked !== undefined && JSON.stringify(checked) === JSON.stringify(expected);
}

export function reportCheckInput(state: string, value: string): Count | undefined {
  if (state === 'not_acquired') return { state };
  if (state === 'measured' && quantity(value)) return { state, value };
}

export function sameReadingVersion(left: CheckReading, right: CheckReading) {
  return left.row.sourceId === right.row.sourceId && left.row.sourceRevision === right.row.sourceRevision;
}

function sameSeries(left: ReportRow, right: ReportRow) {
  return left.cell === right.cell && left.subjectId === right.subjectId && left.definition === right.definition
    && left.sourceId === right.sourceId && left.unit === right.unit && left.utcOffset === right.utcOffset
    && compareTime(left.startAt, right.startAt) === 0 && compareTime(left.endBefore, right.endBefore) === 0;
}

export function reportVerdict(input: Count, editor: CheckReading, candidate: CheckReading) {
  if (!sameSeries(editor.row, candidate.row)) return 'unknown';
  const count = candidate.row;
  if (input.state === 'not_acquired') return count.state === 'not_acquired' ? 'match' : 'mismatch';
  return count.state === 'measured' && input.value === count.value ? 'match' : 'mismatch';
}

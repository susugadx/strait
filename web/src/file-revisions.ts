import { ApiError } from './api.ts';
import type { Scope } from './contract.ts';
import { readFileReport, type FileDay, type FileMedium, type FileReportResult } from './file-report.ts';

type Reading = FileDay['total'];

export interface RevisedDay {
  day: string;
  before: FileDay | undefined;
  after: FileDay | undefined;
  totalChanged: boolean;
  impressionsChanged: boolean;
  details: { label: string; before: Reading; after: Reading }[];
}

export interface FileRevisions {
  specified: FileReportResult;
  latest: FileReportResult;
  changes: RevisedDay[];
}

interface RevisionGroup {
  kind: 'all' | 'total' | 'impressions' | 'details';
  days: RevisedDay[];
}

export function revisionDayGroups({ specified, changes }: FileRevisions): RevisionGroup[] {
  // 同じ日が複数の区分に該当する。全体は区分の合計ではなく、元の変更日を使う。
  const groups: RevisionGroup[] = [
    { kind: 'all', days: changes },
    { kind: 'total', days: changes.filter(row => row.totalChanged) },
  ];
  if (specified.report.medium === 'search_console') {
    groups.push({ kind: 'impressions', days: changes.filter(row => row.impressionsChanged) });
  }
  groups.push({ kind: 'details', days: changes.filter(row => row.details.length > 0) });
  return groups;
}

export function revisionDaysForDetail({ changes }: FileRevisions, label: string): RevisedDay[] {
  const days: RevisedDay[] = [];
  for (const row of changes) {
    const detail = row.details.find(item => item.label === label);
    if (detail) days.push({ ...row, details: [detail] });
  }
  return days;
}

// 行・列なしは null、欠測は値と確度がともに null のセル。件数は十進文字列のまま照合する。
function changed(before: Reading, after: Reading) {
  return before?.value !== after?.value || before?.finality !== after?.finality;
}

function correctionValue(cell: Reading): bigint | 'absent' | 'missing' | 'provisional' {
  if (cell === null) return 'absent';
  if (cell.value === null) return 'missing';
  return cell.finality === 'final' ? BigInt(cell.value) : 'provisional';
}

export function correctionDifference(before: Reading, after: Reading) {
  const specified = correctionValue(before);
  const latest = correctionValue(after);
  if (typeof specified === 'bigint' && typeof latest === 'bigint') return latest - specified;
  return {
    before: typeof specified === 'bigint' ? null : specified,
    after: typeof latest === 'bigint' ? null : latest,
  };
}

function detailsByLabel(row: FileDay | undefined) {
  return new Map(row?.details.map(({ label, cell }) => [label, cell]));
}

function revisedDays(specified: FileDay[], latest: FileDay[]) {
  const original = new Map(specified.map(row => [row.day, row]));
  const current = new Map(latest.map(row => [row.day, row]));
  const days = new Set([...original.keys(), ...current.keys()]);
  const changes: RevisedDay[] = [];
  for (const day of [...days].sort()) {
    const before = original.get(day);
    const after = current.get(day);
    const totalChanged = changed(before?.total ?? null, after?.total ?? null);
    const impressionsChanged = changed(before?.impressions ?? null, after?.impressions ?? null);
    const left = detailsByLabel(before);
    const right = detailsByLabel(after);
    const details: RevisedDay['details'] = [];
    for (const label of new Set([...left.keys(), ...right.keys()])) {
      const a = left.get(label) ?? null;
      const b = right.get(label) ?? null;
      if (changed(a, b)) details.push({ label, before: a, after: b });
    }
    if (totalChanged || impressionsChanged || details.length) {
      changes.push({ day, before, after, totalChanged, impressionsChanged, details });
    }
  }
  return changes;
}

export async function readFileRevisions(token: string, scope: Scope<'acquisition'>, medium: FileMedium,
  revision: number, signal: AbortSignal): Promise<FileRevisions> {
  const specified = await readFileReport(token, scope, medium, revision, signal);
  signal.throwIfAborted();
  const latest = await readFileReport(token, scope, medium, undefined, signal);
  signal.throwIfAborted();
  const a = specified.report;
  const b = latest.report;
  if (a.source_id !== b.source_id || a.property_id !== b.property_id || a.region !== b.region
    || a.period_start !== b.period_start || a.period_end !== b.period_end || b.revision < a.revision) {
    throw new ApiError('unavailable');
  }
  const changes = revisedDays(a.days, b.days);
  if (a.revision === b.revision && (changes.length || specified.acquired_at !== latest.acquired_at
    || specified.available_at !== latest.available_at)) throw new ApiError('unavailable');
  return { specified, latest, changes };
}

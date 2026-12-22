import { isId, type Evidence, type Period, type Scope, type SourceVersion, type Version } from './contract.ts';
import { consistentUnitCosts, matchesResult, quantity, type Basis, type UnitCost } from './unit-cost.ts';
import { sameVersion, validText } from './model.ts';
import { parseOutcomes } from './outcomes.ts';
import { actionTime, sourceTime, timestamp, canAppend, lastAction, compareTime, validActionNote, type ActionEvent, type ActionHistory } from './actions.ts';
import {
  assessments, changes, editorKey, fields, memoKey, sameSources,
  type Count, type Memo, type Observation, type References, type SheetDraft, type SheetPurpose, type SheetVersion, type SheetWork,
} from './sheet.ts';

function object(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

function text(value: unknown): value is string {
  return typeof value === 'string' && validText(value);
}

function revision(value: unknown) {
  return typeof value === 'number' && Number.isInteger(value) && value > 0 && value <= 2147483647;
}

function source(value: unknown): value is SourceVersion {
  return object(value) && isId(value.source_id) && revision(value.revision);
}

function version(value: unknown): value is Version {
  return object(value) && isId(value.artifact_id) && revision(value.revision);
}

function period(value: unknown) {
  return object(value) && text(value.start_at) && text(value.end_at) && text(value.time_zone);
}

function evidence(value: unknown): value is Evidence {
  return object(value) && source(value.source) && text(value.locator) && text(value.acquired_at)
    && text(value.usage_terms) && (value.published_at === null || text(value.published_at))
    && (value.period === null || period(value.period));
}

function count(value: unknown): value is Count {
  return object(value) && (value.state === 'not_acquired'
    ? Object.keys(value).length === 1
    : value.state === 'measured' && Object.keys(value).length === 2 && quantity(value.value));
}

function detailSource(value: unknown): value is SourceVersion {
  return source(value) && Object.keys(value).length === 2;
}

function observation(value: unknown): value is Observation {
  if (!object(value) || !isId(value.subject_id) || !period(value.period) || value.unit !== '件'
    || !text(value.event_definition) || !text(value.reception_definition) || !count(value.events) || !count(value.receptions)) return false;
  if (!('unit_cost_sources' in value)) return !('unit_cost' in value);
  const refs = value.unit_cost_sources;
  return Object.keys(value).length === 8 && object(refs) && Object.keys(refs).length === 2
    && detailSource(refs.cost) && detailSource(refs.receptions) && refs.cost.source_id !== refs.receptions.source_id;
}

// 集計本文は元の表記、出典側はサーバーで整形された時刻になる。オフセットとマイクロ秒まで照合する。
function validPeriod({ start_at, end_at, time_zone }: Period) {
  const matches = (stamp: string) => sourceTime(stamp.toUpperCase())
    && stamp.toUpperCase().replace(/Z$/, '+00:00').slice(-6) === time_zone;
  return matches(start_at) && matches(end_at) && compareTime(start_at, end_at) < 0;
}

function duration(period: Period) {
  // 長い期間もマイクロ秒単位で比較する。actionTime の second は秒境界のミリ秒。
  const start = actionTime(period.start_at.toUpperCase());
  const end = actionTime(period.end_at.toUpperCase());
  return BigInt(end.second - start.second) * 1000n + BigInt(end.micros - start.micros);
}

function sourceDates(item: Evidence) {
  return sourceTime(item.acquired_at.toUpperCase())
    && (item.published_at === null || sourceTime(item.published_at.toUpperCase()));
}

function matchesPeriod(item: Evidence, period: Period) {
  return item.period !== null && validPeriod(item.period) && item.period.time_zone === period.time_zone
    && compareTime(item.period.start_at, period.start_at) === 0 && compareTime(item.period.end_at, period.end_at) === 0;
}

function basis<Unit extends '円' | '件'>(value: unknown, unit: Unit, expected: SourceVersion,
  after: Observation, summary: Evidence): value is Basis<Unit> {
  if (!object(value) || Object.keys(value).length !== 2 || !evidence(value.evidence) || !object(value.content)) return false;
  const { evidence: item, content } = value;
  if (Object.keys(item).length !== 6 || !detailSource(item.source) || memoKey(item.source) !== memoKey(expected)
    || item.source.source_id === summary.source.source_id || item.usage_terms !== summary.usage_terms
    || !sourceDates(item)
    || !matchesPeriod(item, after.period) || Object.keys(content).length !== 4 || content.unit !== unit
    || content.subject_id !== after.subject_id || content.reception_definition !== after.reception_definition) return false;
  const reading = content.observation;
  return object(reading) && (reading.state === 'not_acquired' ? Object.keys(reading).length === 1
    : reading.state === 'measured' && Object.keys(reading).length === 3 && quantity(reading.value)
      && (reading.finality === 'final' || reading.finality === 'provisional'));
}

function unitCost(value: unknown, items: Evidence[], content: Observation[]): value is UnitCost {
  const after = content[1];
  const refs = after.unit_cost_sources;
  if (!refs || !object(value) || Object.keys(value).length !== 3
    || !basis(value.cost, '円', refs.cost, after, items[1])
    || !basis(value.receptions, '件', refs.receptions, after, items[1])) return false;
  const reading = value.receptions.content.observation;
  return (reading.state === 'not_acquired' ? after.receptions.state === 'not_acquired'
    : after.receptions.state === 'measured' && reading.value === after.receptions.value)
    && matchesResult(value.cost.content.observation, reading, value.result);
}

function known<T extends object>(labels: T, key: unknown): key is keyof T {
  return typeof key === 'string' && Object.hasOwn(labels, key);
}

// 比較可否や増減を決めるのはサーバー。画面では目的に応じた項目と対応する出典版の揃った組だけを受け取る。
function references(purpose: SheetPurpose, items: unknown, content: unknown, row: Record<string, unknown>): References | undefined {
  const { comparison } = row;
  if (!Array.isArray(items) || !items.length || !items.every(evidence)
    || !Array.isArray(content) || items.length !== content.length || 'unit_cost_sources' in row) return;
  if (purpose === 'acquisition') {
    if (comparison === null && !('unit_cost' in row) && content.every(text)) return { evidence: items, content, comparison };
    return;
  }
  if (items.length !== 2 || !content.every(observation) || content[0].unit_cost_sources || !object(comparison)) return;
  const [before, after] = content;
  if (before.subject_id !== after.subject_id || before.reception_definition !== after.reception_definition
    || before.event_definition !== after.event_definition || before.period.time_zone !== after.period.time_zone
    || !content.every((row, i) => sourceDates(items[i]) && validPeriod(row.period) && matchesPeriod(items[i], row.period))
    || compareTime(before.period.end_at, after.period.start_at) > 0
    || duration(before.period) !== duration(after.period)) return;
  const { events, receptions, assessment } = comparison;
  if (!known(changes, events) || !known(changes, receptions) || !known(assessments, assessment)) return;
  const refs = { evidence: items, content, comparison: { events, receptions, assessment } };
  if (!('unit_cost' in row)) return content[1].unit_cost_sources ? undefined : refs;
  if (unitCost(row.unit_cost, items, content)) return { ...refs, unit_cost: row.unit_cost };
}

function matchesDraft(draft: unknown, refs: References): draft is SheetDraft {
  if (!object(draft) || 'unit_cost' in draft || 'unit_cost_sources' in draft) return false;
  if (refs.comparison) {
    return !('kind' in draft) && !('article' in draft) && fields.report.every(field => text(draft[field]))
      && source(draft.before) && source(draft.after) && sameSources([draft.before, draft.after], refs.evidence);
  }
  const { kind, source_versions } = draft;
  if (kind !== 'article' && kind !== 'social' && kind !== 'site') return false;
  return (kind === 'article' ? !('article' in draft) : version(draft.article))
    && fields[kind].every(field => text(draft[field]))
    && Array.isArray(source_versions) && source_versions.every(source) && sameSources(source_versions, refs.evidence);
}

function actionEvent(value: unknown): value is ActionEvent {
  if (!object(value) || Object.keys(value).length !== 9 || !version(value) || !isId(value.action_id)
    || !validActionNote(value.note) || !timestamp(value.recorded_at)) return false;
  const { disposition, implementation_id, performed_at, review_at } = value;
  if (disposition === 'accepted') {
    return isId(implementation_id) && timestamp(performed_at) && timestamp(review_at)
      && compareTime(performed_at, value.recorded_at) <= 0 && compareTime(performed_at, review_at) < 0;
  }
  if (implementation_id !== null || performed_at !== null) return false;
  return (disposition === 'deferred' && timestamp(review_at)) || (disposition === 'rejected' && review_at === null);
}

function readActions(result: Record<string, unknown>, saved: Map<string, SheetVersion>) {
  if (!Object.hasOwn(result, 'can_record_action') && !Object.hasOwn(result, 'actions')) return false;
  if (typeof result.can_record_action !== 'boolean' || !Array.isArray(result.actions)) return;
  // 同時刻でも受付順を維持し、同じ施策 ID を別の保存版で使い回さない。
  const histories = new Map<string, ActionHistory>();
  for (const event of result.actions) {
    if (!actionEvent(event)) return;
    const draft = saved.get(editorKey(event));
    if (!draft) return;
    const history = histories.get(event.action_id);
    if (history) {
      if (!canAppend(lastAction(history), event, event.disposition)) return;
      history.push(event);
    } else {
      const first: ActionHistory = [event];
      draft.actions.push(first);
      histories.set(event.action_id, first);
    }
  }
  return result.can_record_action;
}

export function parseSheet(scope: Scope<SheetPurpose>, result: Record<string, unknown>): SheetWork | undefined {
  const { objective, sources, drafts } = result;
  if (!text(objective) || !Array.isArray(sources) || !sources.every(object) || !Array.isArray(drafts)) return;
  let latest: References | null = null;
  if ('current_status' in result) {
    if (scope.purpose !== 'client_operations' || result.current_status !== 'waiting'
      || sources.length !== 0 || result.comparison !== null || 'previous_sources' in result
      || 'unit_cost' in result || 'unit_cost_sources' in result) return;
  } else {
    const current = references(scope.purpose, sources.map(item => item.evidence), sources.map(item => item.content), result);
    if (!current) return;
    latest = current;
  }
  const memos: Memo[] = [];
  if (scope.purpose === 'acquisition' && latest) {
    const previous = result.previous_sources === undefined ? [] : result.previous_sources;
    if (!Array.isArray(previous)) return;
    const current = new Map(latest.evidence.map(({ source }) => [source.source_id, source.revision]));
    if (current.size !== latest.evidence.length) return;
    const seen = new Set<string>();
    for (const item of [...sources, ...previous]) {
      if (!object(item) || !evidence(item.evidence) || !text(item.content)) return;
      const { source } = item.evidence;
      const key = memoKey(source);
      const newest = current.get(source.source_id);
      if (!newest || source.revision > newest || seen.has(key)) return;
      seen.add(key);
      memos.push({ evidence: item.evidence, content: item.content });
    }
  }
  const saved = new Map<string, SheetVersion>();
  for (const item of drafts) {
    if (!object(item) || !version(item) || saved.has(editorKey(item))) return;
    const refs = references(scope.purpose, item.cited_sources, item.cited_content, item);
    if (!refs || !matchesDraft(item.draft, refs)) return;
    saved.set(editorKey(item), { artifact_id: item.artifact_id, revision: item.revision, draft: item.draft, references: refs, actions: [] });
  }
  for (const { draft } of saved.values()) {
    if (!('article' in draft)) continue;
    const parent = saved.get(editorKey(draft.article));
    if (!parent || !sameVersion(parent, draft.article) || !('kind' in parent.draft) || parent.draft.kind !== 'article') return;
  }
  const versions = [...saved.values()];
  if (scope.purpose === 'client_operations' && !consistentUnitCosts([
    ...(latest ? [latest] : []), ...versions.map(item => item.references),
  ])) return;
  const canRecordAction = readActions(result, saved);
  if (canRecordAction === undefined) return;
  // 旧応答は両欄がない。履歴や許可の片方だけが届いた場合は仕事を表示しない。
  const legacy = !('can_record_outcome' in result || 'outcomes' in result);
  const canRecordOutcome = legacy ? false : result.can_record_outcome;
  if (typeof canRecordOutcome !== 'boolean' || (!legacy && !('actions' in result))) return;
  const outcomes = legacy ? [] : parseOutcomes(result.outcomes, scope.purpose,
    versions.flatMap(version => version.actions.flat()));
  if (!outcomes) return;
  return { scope, objective, latest, memos, drafts: versions, canRecordAction, outcomes, canRecordOutcome };
}

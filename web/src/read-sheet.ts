import { isId, type Evidence, type Scope, type SourceVersion, type Version } from './contract.ts';
import { sameVersion, validText } from './model.ts';
import { actionTime, canAppend, lastAction, readableYear, validActionNote, type ActionEvent, type ActionHistory } from './actions.ts';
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
    ? !Object.hasOwn(value, 'value')
    : value.state === 'measured' && typeof value.value === 'string' && /^(0|[1-9][0-9]{0,19})$/.test(value.value)
      && BigInt(value.value) <= 18446744073709551615n);
}

function observation(value: unknown): value is Observation {
  return object(value) && isId(value.subject_id) && period(value.period) && value.unit === '件'
    && text(value.event_definition) && text(value.reception_definition) && count(value.events) && count(value.receptions);
}

function known<T extends object>(labels: T, key: unknown): key is keyof T {
  return typeof key === 'string' && Object.hasOwn(labels, key);
}

// 比較可否や増減を決めるのはサーバー。画面では目的に応じた項目と対応する出典版の揃った組だけを受け取る。
function references(purpose: SheetPurpose, items: unknown, content: unknown, comparison: unknown): References | undefined {
  if (!Array.isArray(items) || !items.length || !items.every(evidence)
    || !Array.isArray(content) || items.length !== content.length) return;
  if (purpose === 'acquisition') {
    if (comparison === null && content.every(text)) return { evidence: items, content, comparison };
    return;
  }
  if (items.length !== 2 || !content.every(observation) || !object(comparison)) return;
  const { events, receptions, assessment } = comparison;
  if (!known(changes, events) || !known(changes, receptions) || !known(assessments, assessment)) return;
  return { evidence: items, content, comparison: { events, receptions, assessment } };
}

function matchesDraft(draft: unknown, refs: References): draft is SheetDraft {
  if (!object(draft)) return false;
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

function timestamp(value: unknown): value is string {
  if (typeof value !== 'string'
    || !/^\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,6})?(?:Z|[+-](?:(?:0\d|1[0-3]):[0-5]\d|14:00))$/.test(value)
    || value.startsWith('0000-') || value.endsWith('-00:00') || !readableYear(new Date(actionTime(value).second))) return false;
  const day = value.slice(0, 10);
  return new Date(day).toISOString().startsWith(day);
}

function compareTime(left: string, right: string) {
  const a = actionTime(left);
  const b = actionTime(right);
  return a.second - b.second || a.micros - b.micros;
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
  const latest = references(scope.purpose, sources.map(item => item.evidence), sources.map(item => item.content), result.comparison);
  if (!latest) return;
  const memos: Memo[] = [];
  if (scope.purpose === 'acquisition') {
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
    const refs = references(scope.purpose, item.cited_sources, item.cited_content, item.comparison);
    if (!refs || !matchesDraft(item.draft, refs)) return;
    saved.set(editorKey(item), { artifact_id: item.artifact_id, revision: item.revision, draft: item.draft, references: refs, actions: [] });
  }
  for (const { draft } of saved.values()) {
    if (!('article' in draft)) continue;
    const parent = saved.get(editorKey(draft.article));
    if (!parent || !sameVersion(parent, draft.article) || !('kind' in parent.draft) || parent.draft.kind !== 'article') return;
  }
  const canRecordAction = readActions(result, saved);
  if (canRecordAction === undefined) return;
  return { scope, objective, latest, memos, drafts: [...saved.values()], canRecordAction };
}

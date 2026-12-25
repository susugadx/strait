import { compareTime, sourceTime } from './actions.ts';
import { ApiError, matchesScope, resultOf } from './api.ts';
import { isId, type Evidence, type Period, type Scope, type SourceVersion } from './contract.ts';
import { validText } from './model.ts';

type IdeaScope = Scope<'exploration'>;
export type OptionRef = { option_id: string; revision: number };
export type Estimate = { value: string; unit: string; period: Period; basis: string };
export type Finding = { state: 'unchecked' } | { state: 'observed'; detail: string; source_versions: SourceVersion[] };
export type IdeaSource = { evidence: Evidence; region: string; observed_at: string };
type Plan = { method: string; criteria: string };

export interface IdeaOption {
  option: OptionRef;
  name: string;
  proposal: string;
  demand_hypothesis: string;
  estimated_cost: Estimate | null;
  expected_gross_profit: Estimate | null;
  estimated_work_time: Estimate | null;
  recurring_burden: string | null;
  complaints: Finding;
  willingness_to_pay: Finding;
  source_versions: SourceVersion[];
  test_plan: Plan | null;
}

export const decisions = { continue: '継続', change: '変更', decline: '見送り' } as const;
type Decision = keyof typeof decisions;

export interface IdeaResult {
  result_id: string;
  option: OptionRef;
  period: Period;
  observed: string;
  source_versions: SourceVersion[];
  decision: Decision;
  reason: string;
  decided_at: string;
  reevaluate_at: string;
}

export interface IdeaRecord {
  scope: IdeaScope;
  question: string;
  options: IdeaOption[];
  sources: IdeaSource[];
  results: IdeaResult[];
}

export type IdeasWork = { scope: IdeaScope } & (
  { revision: null; record: null } | { revision: number; record: IdeaRecord }
);

export interface IdeaSave {
  operation: 'save_draft';
  scope: IdeaScope;
  request_id: string;
  record: IdeaRecord;
}

const maxRevision = 2_147_483_647;
const zonePattern = /^[+-](?:(?:0\d|1[0-3]):[0-5]\d|14:00)$/;

function object(value: unknown, size: number): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length === size;
}

function text(value: unknown): value is string {
  return typeof value === 'string' && validText(value);
}

function revision(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= maxRevision;
}

function list<T>(value: unknown, valid: (item: unknown) => item is T): value is T[] {
  return Array.isArray(value) && value.every(valid);
}

export function optionKey(ref: OptionRef) {
  return ref.option_id + '/' + ref.revision;
}

export function workPeriods(latest: IdeaOption[]) {
  const periods: Period[] = [];
  for (const row of latest) {
    const estimate = row.estimated_work_time;
    if (estimate && !periods.some(window => sameWindow(window, estimate.period))) periods.push(estimate.period);
  }
  return periods;
}

function sameWindow(left: Period, right: Period) {
  return left.time_zone === right.time_zone && compareTime(left.start_at, right.start_at) === 0
    && compareTime(left.end_at, right.end_at) === 0;
}

export function timeBalance(estimate: Estimate | null, window: Period | undefined, minutes: string) {
  if (!estimate) return '比較保留（工数が未試算）';
  if (!window || !sameWindow(window, estimate.period)) return '比較保留（対象期間が異なります）';
  if (estimate.unit !== '分' && estimate.unit !== '時間') return '比較保留（単位は分・時間のみ対応）';
  if (!minutes) return '使える時間が未入力です';
  if (minutes.length + estimate.value.length > 1024) return '比較保留（画面の計算上限は両方の数値で計1024文字です）';
  if (!/^\d+$/.test(minutes)) return '0以上の整数で入力してください';

  // 小数部の桁をそろえた整数で差を取り、端数を丸めずに分へ戻す。
  const [whole, fraction = ''] = estimate.value.split('.');
  const needed = BigInt(whole + fraction) * (estimate.unit === '時間' ? 60n : 1n);
  const difference = BigInt(minutes + '0'.repeat(fraction.length)) - needed;
  if (difference === 0n) return 'ちょうど';
  const digits = String(difference < 0n ? -difference : difference).padStart(fraction.length + 1, '0');
  const point = digits.length - fraction.length;
  const decimal = digits.slice(point).replace(/0+$/, '');
  return (difference > 0n ? '余り ' : '不足 ') + digits.slice(0, point) + (decimal && '.' + decimal) + ' 分';
}

export function dueReevaluations(record: IdeaRecord, checkedAt: string) {
  const options = new Map(record.options.map(row => [optionKey(row.option), row]));
  const due: { option: IdeaOption; result: IdeaResult }[] = [];
  for (const result of record.results) {
    if (compareTime(result.reevaluate_at, checkedAt) > 0) continue;
    const option = options.get(optionKey(result.option));
    if (option) due.push({ option, result });
  }
  return due;
}

export function sourceKey(ref: SourceVersion) {
  return ref.source_id + '/' + ref.revision;
}

function sourceRef(value: unknown): value is SourceVersion {
  return object(value, 2) && isId(value.source_id) && revision(value.revision);
}

function sourceRefs(value: unknown): value is SourceVersion[] {
  return list(value, sourceRef) && new Set(value.map(sourceKey)).size === value.length;
}

function optionRef(value: unknown): value is OptionRef {
  return object(value, 2) && isId(value.option_id) && revision(value.revision);
}

function offset(stamp: string) {
  return stamp.endsWith('Z') ? '+00:00' : stamp.slice(-6);
}

function period(value: unknown): value is Period {
  return object(value, 3) && sourceTime(value.start_at) && sourceTime(value.end_at)
    && value.time_zone === offset(value.start_at) && value.time_zone === offset(value.end_at)
    && compareTime(value.start_at, value.end_at) < 0;
}

function estimate(value: unknown): value is Estimate {
  return object(value, 4) && typeof value.value === 'string' && /^-?(?:0|[1-9]\d*)(?:\.\d+)?$/.test(value.value)
    && text(value.unit) && period(value.period) && text(value.basis);
}

function finding(value: unknown): value is Finding {
  if (object(value, 1) && value.state === 'unchecked') return true;
  return object(value, 3) && value.state === 'observed' && text(value.detail)
    && sourceRefs(value.source_versions) && value.source_versions.length > 0;
}

function plan(value: unknown): value is Plan {
  return object(value, 2) && text(value.method) && text(value.criteria);
}

function ideaOption(value: unknown): value is IdeaOption {
  return object(value, 12) && optionRef(value.option) && text(value.name) && text(value.proposal)
    && text(value.demand_hypothesis) && (value.estimated_cost === null || estimate(value.estimated_cost))
    && (value.expected_gross_profit === null || estimate(value.expected_gross_profit))
    && (value.estimated_work_time === null || (estimate(value.estimated_work_time) && !value.estimated_work_time.value.startsWith('-')))
    && (value.recurring_burden === null || text(value.recurring_burden))
    && finding(value.complaints) && finding(value.willingness_to_pay) && sourceRefs(value.source_versions)
    && (value.test_plan === null || plan(value.test_plan));
}

function evidence(value: unknown): value is Evidence {
  return object(value, 6) && sourceRef(value.source) && text(value.locator) && sourceTime(value.acquired_at)
    && (value.published_at === null || sourceTime(value.published_at))
    && (value.period === null || period(value.period)) && text(value.usage_terms);
}

function ideaSource(value: unknown): value is IdeaSource {
  return object(value, 3) && evidence(value.evidence) && text(value.region) && sourceTime(value.observed_at);
}

function decision(value: unknown): value is Decision {
  return value === 'continue' || value === 'change' || value === 'decline';
}

function resultTimes(window: Period, decided: string, reevaluate: string) {
  return compareTime(window.end_at, decided) <= 0 && compareTime(decided, reevaluate) <= 0;
}

function ideaResult(value: unknown): value is IdeaResult {
  return object(value, 9) && isId(value.result_id) && optionRef(value.option) && period(value.period)
    && text(value.observed) && sourceRefs(value.source_versions) && decision(value.decision) && text(value.reason)
    && sourceTime(value.decided_at) && sourceTime(value.reevaluate_at)
    && resultTimes(value.period, value.decided_at, value.reevaluate_at);
}

function findingSources(finding: Finding) {
  return finding.state === 'observed' ? finding.source_versions : [];
}

function optionSources(item: IdeaOption) {
  return [...item.source_versions, ...findingSources(item.complaints), ...findingSources(item.willingness_to_pay)];
}

// 判断に使った案の版と結果だけを照合する。ほかの版への後日の訂正は妨げない。
function availableAtDecision(record: IdeaRecord): boolean {
  const available = new Map(record.sources.map(({ evidence, observed_at }) => [
    sourceKey(evidence.source), compareTime(evidence.acquired_at, observed_at) < 0 ? observed_at : evidence.acquired_at,
  ]));
  const latest = new Map<string, string>();
  for (const row of record.options) {
    const key = optionKey(row.option);
    for (const ref of optionSources(row)) {
      const at = available.get(sourceKey(ref));
      if (!at) return false;
      const previous = latest.get(key);
      if (!previous || compareTime(previous, at) < 0) latest.set(key, at);
    }
  }
  return record.results.every(result => {
    const time = latest.get(optionKey(result.option));
    return (!time || compareTime(time, result.decided_at) <= 0) && result.source_versions.every(ref => {
      const at = available.get(sourceKey(ref));
      return !!at && compareTime(at, result.decided_at) <= 0;
    });
  });
}

function recordShape(value: unknown, scope: IdeaScope): value is IdeaRecord {
  return object(value, 5) && object(value.scope, 3) && matchesScope(value.scope, scope) && text(value.question)
    && list(value.options, ideaOption) && list(value.sources, ideaSource) && list(value.results, ideaResult);
}

function validRecord(value: unknown, scope: IdeaScope): value is IdeaRecord {
  if (!recordShape(value, scope)) return false;
  const { options, sources, results } = value;
  const versions = new Map(options.map(row => [optionKey(row.option), row]));
  if (versions.size !== options.length || new Set(options.map(row => row.option.option_id)).size < 2) return false;
  if (options.some(({ option }) => option.revision > 1
    && !versions.has(optionKey({ ...option, revision: option.revision - 1 })))) return false;
  if (new Set(results.map(item => item.result_id)).size !== results.length
    || results.some(item => !versions.get(optionKey(item.option))?.test_plan)) return false;

  const cited = new Set([
    ...options.flatMap(optionSources),
    ...results.flatMap(item => item.source_versions),
  ].map(sourceKey));
  return cited.size === sources.length && sources.every(item => cited.delete(sourceKey(item.evidence.source)))
    && availableAtDecision(value);
}

export async function readIdeas(token: string, scope: IdeaScope, signal?: AbortSignal): Promise<IdeasWork> {
  if (scope.purpose !== 'exploration') throw new ApiError('unavailable');
  const result = await resultOf(token, '/api/work', { operation: 'read_work', scope }, signal);
  if (result?.operation === 'read_work' && matchesScope(result.scope, scope)) {
    if (result.revision === null && result.record === null) return { scope, revision: null, record: null };
    if (revision(result.revision) && validRecord(result.record, scope)) {
      return { scope, revision: result.revision, record: result.record };
    }
  }
  throw new ApiError('unavailable');
}

export async function saveIdeas(token: string, request: IdeaSave, expectedRevision: number): Promise<number> {
  if (request.scope.purpose !== 'exploration' || !matchesScope(request.record.scope, request.scope)) {
    throw new ApiError('unavailable');
  }
  const result = await resultOf(token, '/api/work', request);
  if (result?.operation !== 'save_draft' || !matchesScope(result.scope, request.scope)
    || result.request_id !== request.request_id || !revision(result.revision) || result.revision !== expectedRevision) {
    throw new ApiError('unavailable');
  }
  return result.revision;
}

export interface InitialOption extends Plan {
  name: string;
  proposal: string;
  demand_hypothesis: string;
}

function initialOption(input: InitialOption, testPlan: Plan | null): IdeaOption {
  return {
    option: { option_id: crypto.randomUUID(), revision: 1 }, name: input.name, proposal: input.proposal,
    demand_hypothesis: input.demand_hypothesis, estimated_cost: null, expected_gross_profit: null,
    estimated_work_time: null, recurring_burden: null, complaints: { state: 'unchecked' },
    willingness_to_pay: { state: 'unchecked' }, source_versions: [],
    test_plan: testPlan,
  };
}

function saveRequest(record: IdeaRecord): IdeaSave {
  return { operation: 'save_draft', scope: record.scope, request_id: crypto.randomUUID(), record };
}

export function buildInitial(work: IdeasWork, question: string, inputs: [InitialOption, InitialOption]): IdeaSave | string {
  if (work.record) return '保存された問いを読み直してください。';
  if (!text(question) || inputs.some(input => ![
    input.name, input.proposal, input.demand_hypothesis,
  ].every(text))) return '問いと2案の名前、提案内容、需要の仮説を入力してください。';

  const candidates = inputs.map(input => {
    const { method, criteria } = input;
    const testPlan = /\P{White_Space}/u.test(method) || /\P{White_Space}/u.test(criteria)
      ? { method, criteria } : null;
    return { input, testPlan };
  });
  const incomplete = candidates.findIndex(({ testPlan }) => testPlan !== null && !plan(testPlan));
  if (incomplete >= 0) return `案 ${incomplete + 1} の試験方法と判定基準を入力してください。`;

  return saveRequest({
    scope: work.scope, question, options: candidates.map(({ input, testPlan }) => initialOption(input, testPlan)),
    sources: [], results: [],
  });
}

function currentOption(record: IdeaRecord, target: OptionRef) {
  if (!revision(target.revision + 1) || record.options.some(item =>
    item.option.option_id === target.option_id && item.option.revision > target.revision)) return;
  return record.options.find(item => optionKey(item.option) === optionKey(target));
}

function reviseOption(record: IdeaRecord, row: IdeaOption) {
  const option = { ...row.option, revision: row.option.revision + 1 };
  return saveRequest({ ...record, options: [...record.options, { ...row, option }] });
}

export function buildPlan(work: IdeasWork, target: OptionRef, input: Plan): IdeaSave | string {
  const { record } = work;
  const option = record && currentOption(record, target);
  if (!record || !option || option.test_plan) return '試験計画がまだない最新の案を選んでください。';
  const { method, criteria } = input;
  if (!plan({ method, criteria })) return '試験方法と判定基準を入力してください。';
  return reviseOption(record, { ...option, test_plan: { method, criteria } });
}

export const estimateFields = [
  ['estimated_cost', '見込費用'], ['expected_gross_profit', '見込粗利'], ['estimated_work_time', '見込工数'],
] as const;
export type EstimateField = typeof estimateFields[number][0];
export type ComparedField = Exclude<keyof IdeaOption, 'option' | 'source_versions'>;

function sameRefs(a: SourceVersion[], b: SourceVersion[]) {
  const keys = new Set(a.map(sourceKey));
  return a.length === b.length && b.every(ref => keys.has(sourceKey(ref)));
}

function sameFinding(a: Finding, b: Finding) {
  if (a.state === 'unchecked' || b.state === 'unchecked') return a.state === b.state;
  return a.detail === b.detail && sameRefs(a.source_versions, b.source_versions);
}

function sameEstimate(a: Estimate | null, b: Estimate | null) {
  if (a === null || b === null) return a === b;
  return a.value === b.value && a.unit === b.unit && a.basis === b.basis
    && a.period.start_at === b.period.start_at && a.period.end_at === b.period.end_at
    && a.period.time_zone === b.period.time_zone;
}

// 出典の並び替えは同じ扱い。引用版だけの訂正と試算の根拠だけの変更も表示する。
export function changedIdeaFields(then: IdeaOption, latest: IdeaOption): ComparedField[] | undefined {
  if (then.option.option_id !== latest.option.option_id || then.option.revision >= latest.option.revision) return;
  const changes: ComparedField[] = [];
  if (then.name !== latest.name) changes.push('name');
  if (then.proposal !== latest.proposal || !sameRefs(then.source_versions, latest.source_versions)) changes.push('proposal');
  if (then.demand_hypothesis !== latest.demand_hypothesis) changes.push('demand_hypothesis');
  if (!sameFinding(then.complaints, latest.complaints)) changes.push('complaints');
  if (!sameFinding(then.willingness_to_pay, latest.willingness_to_pay)) changes.push('willingness_to_pay');
  for (const [key] of estimateFields) {
    if (!sameEstimate(then[key], latest[key])) changes.push(key);
  }
  if (then.recurring_burden !== latest.recurring_burden) changes.push('recurring_burden');
  if (then.test_plan?.method !== latest.test_plan?.method || then.test_plan?.criteria !== latest.test_plan?.criteria) {
    changes.push('test_plan');
  }
  return changes;
}

type FigureInput = { value: string; unit: string; clear: boolean };
type EstimateInput = Record<EstimateField, FigureInput> & {
  start: string; end: string; zone: string; basis: string; burden: string; clearBurden: boolean;
};

export function buildEstimates(work: IdeasWork, target: OptionRef, input: EstimateInput): IdeaSave | string {
  const { record } = work;
  const option = record && currentOption(record, target);
  if (!record || !option) return '試算する案の最新版を選んでください。';
  const { start, end, zone, basis, burden, clearBurden } = input;
  const next = { ...option };
  const hasNumbers = estimateFields.some(([key]) => input[key].value || input[key].unit);
  if (!hasNumbers && (start || end || zone || basis)) return '対象期間と根拠に対応する試算値を入力してください。';
  if (hasNumbers && (!zonePattern.test(zone) || zone === '-00:00')) {
    return '試算の UTC オフセットを入力してください。';
  }
  const window = { start_at: fromLocal(start, zone), end_at: fromLocal(end, zone), time_zone: zone };
  let changed = false;
  for (const [key, label] of estimateFields) {
    const { value, unit, clear } = input[key];
    if (clear) {
      if (value || unit) return label + 'を未試算に戻す場合は数値と単位を空にしてください。';
      next[key] = null;
      changed ||= option[key] !== null;
      continue;
    }
    if (!value && !unit) continue;
    if (!period(window) || !text(basis)) return '対象期間の開始・終了日時と試算の根拠を確認してください。';
    const figure = { value, unit, period: window, basis };
    if (!estimate(figure)) return label + 'は十進数と単位を両方入力してください。';
    if (key === 'estimated_work_time' && value.startsWith('-')) return '見込工数は0以上の符号なしの値で入力してください。';
    next[key] = figure;
    const prior = option[key];
    changed ||= !prior || prior.value !== value || prior.unit !== unit || prior.basis !== basis
      || prior.period.start_at !== window.start_at || prior.period.end_at !== window.end_at;
  }
  if (clearBurden && burden) return '継続負担を未確認に戻す場合は内容を空にしてください。';
  if (burden && !text(burden)) return '継続負担の内容を確認してください。';
  if (clearBurden || burden) next.recurring_burden = clearBurden ? null : burden;
  if (!changed && option.recurring_burden === next.recurring_burden) return '変更する試算か継続負担を入力してください。';
  return reviseOption(record, next);
}

export interface ResultInput {
  start: string;
  end: string;
  zone: string;
  observed: string;
  decision: string;
  reason: string;
  decided: string;
  reevaluate: string;
}

function fromLocal(value: string, zone: string): string | undefined {
  if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d{1,6})?)?$/.test(value)) return;
  const stamp = value + (value.length === 16 ? ':00' : '') + zone;
  return sourceTime(stamp) ? stamp : undefined;
}

export function buildResult(work: IdeasWork, target: OptionRef, input: ResultInput): IdeaSave | string {
  const { record } = work;
  if (!record?.options.some(item => optionKey(item.option) === optionKey(target) && item.test_plan)) {
    return '試験計画を保存した案の版を選んでください。';
  }
  const { zone, observed, decision: chosen, reason } = input;
  if (!text(observed) || !text(reason) || !decision(chosen)) return '結果、判断、理由を入力してください。';
  if (!zonePattern.test(zone) || zone === '-00:00') return '記録の UTC オフセットを入力してください。';
  const start_at = fromLocal(input.start, zone);
  const end_at = fromLocal(input.end, zone);
  const decided_at = fromLocal(input.decided, zone);
  const reevaluate_at = fromLocal(input.reevaluate, zone);
  if (!start_at || !end_at || !decided_at || !reevaluate_at) return '観測期間、判断日時、再評価日時を確認してください。';
  const window = { start_at, end_at, time_zone: zone };
  if (!period(window) || !resultTimes(window, decided_at, reevaluate_at)) {
    return '観測開始、終了、判断、再評価の順に日時を設定してください。';
  }
  const updated: IdeaRecord = { ...record, results: [...record.results, {
    result_id: crypto.randomUUID(), option: target, period: window, observed, source_versions: [],
    decision: chosen, reason, decided_at, reevaluate_at,
  }] };
  if (!availableAtDecision(updated)) return '判断日時までに取得と観測が済んだ資料を使う案の版を選んでください。';
  return saveRequest(updated);
}

import { compareTime, timestamp, validActionNote, type ActionEvent } from './actions.ts';
import { isId, type Period, type Scope } from './contract.ts';
import type { SheetPurpose } from './sheet.ts';

type Metric = 'receptions' | 'visits';
type Finality = 'provisional' | 'final';
type UnavailableObservation = 'not_collected' | 'failed' | 'missing';
type Measurement =
  | { observation_status: 'observed'; finality: Finality; value: number }
  | { observation_status: UnavailableObservation; finality: null; value: null };

type Observation = Measurement & {
  implementation_id: string;
  outcome_id: string;
  metric: Metric;
  period: Period;
  note: string;
};

export type Outcome = Observation & {
  revision: number;
  kind: 'other' | 'supported_business_result';
  unit: 'count';
  observed_at: string;
  measurement_run_id: string;
  source_id: string;
  source_revision: number;
};

export type RecordOutcome = Observation & {
  operation: 'record_outcome';
  scope: Scope<SheetPurpose>;
  request_id: string;
  expected_revision: number;
};

export type OutcomeEdit = {
  metric: Metric;
  start: string;
  end: string;
  startSeconds?: string;
  endSeconds?: string;
  zone: string;
  status: Finality | UnavailableObservation;
  value: string;
  note: string;
};

const maxInteger = 2147483647;
const offsetPattern = /^[+-](?:(?:0\d|1[0-3]):[0-5]\d|14:00)$/;
const localMinute = /^\d{4}-\d\d-\d\dT\d\d:\d\d$/;

function object(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

function outcomeKind(purpose: SheetPurpose) {
  return purpose === 'acquisition' ? 'other' : 'supported_business_result';
}

function metric(value: unknown): value is Metric {
  return value === 'receptions' || value === 'visits';
}

function integer(value: unknown, minimum: number): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= minimum && value <= maxInteger;
}

function finality(value: unknown): value is Finality {
  return value === 'provisional' || value === 'final';
}

function unavailableObservation(value: unknown): value is UnavailableObservation {
  return value === 'not_collected' || value === 'failed' || value === 'missing';
}

function zoneOf(stamp: string) {
  return stamp.endsWith('Z') ? '+00:00' : stamp.slice(-6);
}

function validPeriod(value: unknown): value is Period {
  if (!object(value) || Object.keys(value).length !== 3) return false;
  const { start_at, end_at, time_zone } = value;
  return timestamp(start_at) && timestamp(end_at) && time_zone === zoneOf(start_at) && time_zone === zoneOf(end_at)
    && compareTime(start_at, end_at) < 0;
}

function samePeriod(left: Period, right: Period) {
  return left.time_zone === right.time_zone
    && compareTime(left.start_at, right.start_at) === 0 && compareTime(left.end_at, right.end_at) === 0;
}

function validOutcome(value: unknown, purpose: SheetPurpose): value is Outcome {
  if (!object(value) || Object.keys(value).length !== 15 || !isId(value.implementation_id) || !isId(value.outcome_id)
    || !integer(value.revision, 1) || value.kind !== outcomeKind(purpose) || value.unit !== 'count' || !metric(value.metric)
    || !validPeriod(value.period) || !timestamp(value.observed_at) || compareTime(value.period.end_at, value.observed_at) > 0
    || !isId(value.measurement_run_id) || !isId(value.source_id) || !integer(value.source_revision, 1)
    || !validActionNote(value.note)) return false;
  const { observation_status, finality: state, value: count } = value;
  return observation_status === 'observed'
    ? finality(state) && integer(count, 0)
    : unavailableObservation(observation_status) && state === null && count === null;
}

export function parseOutcomes(input: unknown, purpose: SheetPurpose, events: ActionEvent[]): Outcome[] | undefined {
  if (!Array.isArray(input)) return;

  const implemented = new Map<string, string>();
  for (const event of events) {
    if (event.disposition !== 'accepted' || !isId(event.implementation_id)) continue;
    if (implemented.has(event.implementation_id)) return;
    implemented.set(event.implementation_id, event.performed_at);
  }

  // 受付順で比較する。同じ観測 ID の各版は同じ実施・指標・期間に属する。
  const parsed: Outcome[] = [];
  const latest = new Map<string, Outcome>();
  for (const row of input) {
    if (!validOutcome(row, purpose)) return;
    const performed = implemented.get(row.implementation_id);
    if (!performed || compareTime(row.period.start_at, performed) < 0) return;
    const previous = latest.get(row.outcome_id);
    if (row.revision !== (previous?.revision ?? 0) + 1) return;
    if (previous && (row.implementation_id !== previous.implementation_id || row.metric !== previous.metric
      || !samePeriod(row.period, previous.period))) return;
    latest.set(row.outcome_id, row);
    parsed.push(row);
  }
  return parsed;
}

export function startOutcome(previous?: Outcome): OutcomeEdit {
  if (!previous) {
    return { metric: 'receptions', start: '', end: '', zone: '', status: 'provisional', value: '', note: '' };
  }
  const { metric, period, observation_status, finality, value, note } = previous;
  return {
    metric, start: period.start_at, end: period.end_at, zone: period.time_zone,
    status: observation_status === 'observed' ? finality : observation_status, value: value === null ? '' : String(value), note,
  };
}

// 端末の日時選択で扱えない小数秒も文字列のまま期間の検査へ渡す。
function seconds(raw = '') {
  return raw === '' ? '00' : raw.replace(/^(\d)(?=\.|$)/, '0$1');
}

function editPeriod({ start, end, startSeconds, endSeconds, zone }: OutcomeEdit) {
  if (!localMinute.test(start) || !localMinute.test(end) || !offsetPattern.test(zone) || zone === '-00:00') return;
  return { start_at: start + ':' + seconds(startSeconds) + zone,
    end_at: end + ':' + seconds(endSeconds) + zone, time_zone: zone };
}

function measurement({ status, value }: OutcomeEdit): Measurement | string {
  if (unavailableObservation(status)) return { observation_status: status, finality: null, value: null };
  const count = Number(value);
  if (!finality(status) || !/^[0-9]+$/.test(value) || !integer(count, 0)) {
    return '実測件数は0から2,147,483,647までの整数で入力してください。';
  }
  return { observation_status: 'observed', finality: status, value: count };
}

export function buildOutcome(
  scope: Scope<SheetPurpose>, event: ActionEvent, edit: OutcomeEdit, previous?: Outcome,
): RecordOutcome | string {
  if (event.disposition !== 'accepted' || !isId(event.implementation_id) || !timestamp(event.performed_at)) {
    return '実施済みの施策を選んでください。';
  }
  if (previous && (previous.implementation_id !== event.implementation_id || previous.kind !== outcomeKind(scope.purpose)
    || previous.revision === maxInteger)) return '訂正する結果の版を選び直してください。';

  if (!previous && !edit.zone) return '観測資料のUTCとの時差を入力してください。';
  const period = previous?.period ?? editPeriod(edit);
  if (!validPeriod(period)) return '開始と終了の日時、時差を確認してください。';
  if (compareTime(period.start_at, event.performed_at) < 0) return '観測の開始は施策の実施日時以降にしてください。';
  // 終了済みかどうかは保存時にDBの記録日時で判定する。

  const selectedMetric = previous?.metric ?? edit.metric;
  if (!metric(selectedMetric)) return '観測する指標を選んでください。';
  if (!validActionNote(edit.note)) return '結果の注記を2,000文字以内で入力してください。';
  const observation = measurement(edit);
  if (typeof observation === 'string') return observation;

  return {
    operation: 'record_outcome', scope, request_id: crypto.randomUUID(), implementation_id: event.implementation_id,
    outcome_id: previous?.outcome_id ?? crypto.randomUUID(), expected_revision: previous?.revision ?? 0,
    metric: selectedMetric, period, note: edit.note, ...observation,
  };
}

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { buildOutcome, parseOutcomes, startOutcome } from '../src/outcomes.ts';

const id = suffix => '00000000-0000-4000-8000-' + String(suffix).padStart(12, '0');
const scope = { business_id: id(1), work_id: id(2), purpose: 'client_operations' };
const accepted = {
  artifact_id: id(10), revision: 1, action_id: id(11), implementation_id: id(12), disposition: 'accepted',
  performed_at: '2025-02-01T15:00:00.000001Z', recorded_at: '2025-02-02T01:00:00Z',
  review_at: '2025-02-09T00:00:00Z', note: '架空の施策を実施',
};
const held = { ...accepted, action_id: id(13), disposition: 'deferred', implementation_id: null, performed_at: null };
const another = { ...accepted, revision: 2, action_id: id(14), implementation_id: id(15) };

const period = {
  start_at: '2025-02-02T00:00:00.000001+09:00',
  end_at: '2025-02-03T10:00:00+09:00',
  time_zone: '+09:00',
};
const first = {
  implementation_id: accepted.implementation_id, outcome_id: id(20), revision: 1,
  kind: 'supported_business_result', metric: 'receptions', unit: 'count', period,
  observation_status: 'not_collected', finality: null, value: null, note: '架空の受付台帳は未取得',
  observed_at: '2025-02-03T01:00:00Z', measurement_run_id: id(21), source_id: id(22), source_revision: 1,
};
const corrected = {
  ...first, revision: 2, observation_status: 'observed', finality: 'final', value: 0,
  measurement_run_id: id(23), source_id: id(24), note: '架空の受付台帳で実測0件を確認',
};
const second = {
  ...first, outcome_id: id(30), implementation_id: another.implementation_id, metric: 'visits',
  measurement_run_id: id(31), source_id: id(32), observation_status: 'failed',
};
const edit = {
  metric: 'receptions', start: '2025-02-02T00:01', end: '2025-02-03T10:00', zone: '+09:00',
  status: 'provisional', value: '0', note: '架空の受付台帳で確認',
};

test('両業務で実施済みの保存版に全結果を受付順で対応づけ、訂正前と実測0件を保つ', () => {
  const events = [held, accepted, another];
  const input = [first, second, corrected];
  assert.deepEqual(parseOutcomes(input, scope.purpose, events), input);
  const acquisition = input.map(item => ({ ...item, kind: 'other' }));
  assert.deepEqual(parseOutcomes(acquisition, 'acquisition', events), acquisition);
  assert.equal(parseOutcomes(input, 'acquisition', events), undefined);
  assert.deepEqual(parseOutcomes([], scope.purpose, events), []);
  assert.equal(parseOutcomes(null, scope.purpose, events), undefined);
});

test('観測 ID を固定し、保留や孤立、逆順、重複、版抜け、訂正での対象変更を拒否する', () => {
  const events = [held, accepted, another];
  for (const history of [
    [corrected, first],
    [first, corrected, corrected],
    [first, { ...corrected, revision: 3 }],
    [{ ...first, implementation_id: held.action_id }],
    [{ ...first, implementation_id: id(99) }],
    [first, { ...corrected, implementation_id: another.implementation_id }],
    [first, { ...corrected, metric: 'visits' }],
    [first, { ...corrected, period: { ...period, end_at: '2025-02-03T09:00:00+09:00' } }],
    [first, { ...corrected, period: {
      start_at: '2025-02-01T15:00:00.000001Z', end_at: '2025-02-03T01:00:00Z', time_zone: '+00:00',
    } }],
  ]) {
    assert.equal(parseOutcomes(history, scope.purpose, events), undefined, JSON.stringify(history));
  }
  assert.equal(parseOutcomes([first], scope.purpose, [accepted, { ...another, implementation_id: accepted.implementation_id }]), undefined);
});

test('読取で件数と状態、日時、出典を照合し、時刻精度で実施直前と直後を区別する', () => {
  for (const change of [
    { unit: '件' }, { value: 0 }, { finality: 'final' }, { observation_status: 'observed' },
    { source_id: '不正' }, { source_revision: 0 }, { measurement_run_id: null }, { secret: '架空の余分な項目' },
    { note: '\u3000' }, { note: 'あ'.repeat(2001) },
    { observed_at: '2025-02-03T00:59:59.999999Z' },
    { period: { ...period, start_at: '2025-02-02T00:00:00+09:00' } },
    { period: { ...period, start_at: '2025-02-30T00:00:00+09:00', end_at: '2025-03-03T00:00:00+09:00' }, observed_at: '2025-03-03T00:00:00Z' },
    { period: { ...period, start_at: '2025-02-02T00:00:00-09:00' } },
    { period: { ...period, time_zone: '+08:00' } },
  ]) {
    assert.equal(parseOutcomes([{ ...first, ...change }], scope.purpose, [accepted]), undefined, JSON.stringify(change));
  }
  assert.deepEqual(parseOutcomes([first], scope.purpose, [accepted]), [first]);
  for (const value of [null, -1, 1.1, 2147483648, '0']) {
    assert.equal(parseOutcomes([first, { ...corrected, value }], scope.purpose, [accepted]), undefined);
  }
});

test('新規は入力した固定時差を送り、UUIDを要求と観測に一度ずつ発行する', t => {
  assert.deepEqual(startOutcome(), { ...edit, start: '', end: '', zone: '', value: '', note: '' });
  const uuids = [id(41), id(42)];
  const random = t.mock.method(crypto, 'randomUUID', () => uuids.shift());
  assert.deepEqual(buildOutcome(scope, accepted, edit), {
    operation: 'record_outcome', scope, request_id: id(41), implementation_id: accepted.implementation_id,
    outcome_id: id(42), expected_revision: 0, metric: 'receptions',
    period: { ...period, start_at: '2025-02-02T00:01:00+09:00' },
    observation_status: 'observed', finality: 'provisional', value: 0, note: edit.note,
  });
  assert.equal(random.mock.callCount(), 2);
});

test('端末の時差を補わず、同じ冬の日時でも資料の時差を区別する', t => {
  t.mock.method(Date.prototype, 'getTimezoneOffset', () => 240);
  const blank = startOutcome();
  const fields = { ...edit, start: '2025-02-02T10:00', end: '2025-02-02T11:00' };
  const build = zone => buildOutcome(scope, accepted, { ...fields, zone });
  assert.equal(blank.zone, '');
  assert.equal(typeof build(blank.zone), 'string');
  for (const [zone, hour] of [['-05:00', '15'], ['-04:00', '14']]) {
    const request = build(zone);
    assert.equal(request.period.time_zone, zone);
    assert.equal(new Date(request.period.start_at).toISOString(), '2025-02-02T' + hour + ':00:00.000Z');
  }
});

test('実施と同じ秒から始め、1マイクロ秒だけの期間と分の途中からの観測を記録できる', () => {
  const precise = { ...edit, start: '2025-02-02T00:00', end: '2025-02-02T00:00',
    startSeconds: '0.000001', endSeconds: '00.000002' };
  const build = change => buildOutcome(scope, accepted, { ...precise, ...change });
  assert.deepEqual(build({}).period, { ...period, end_at: '2025-02-02T00:00:00.000002+09:00' });
  assert.deepEqual(build({ startSeconds: '15', end: edit.start, endSeconds: '' }).period, {
    ...period, start_at: '2025-02-02T00:00:15+09:00', end_at: '2025-02-02T00:01:00+09:00',
  });
  for (const change of [
    { startSeconds: '00' }, { endSeconds: '00.000001' }, { endSeconds: '60' },
    { endSeconds: '1.0000001' }, { endSeconds: '1e1' }, { endSeconds: '2.' },
  ]) assert.equal(typeof build(change), 'string', JSON.stringify(change));
});

test('訂正は保存済みの指標と精密な期間を保持し、要求 ID だけを新しくする', t => {
  const random = t.mock.method(crypto, 'randomUUID', () => id(43));
  const previous = startOutcome(first);
  assert.deepEqual(previous, {
    metric: 'receptions', start: period.start_at, end: period.end_at, zone: '+09:00',
    status: 'not_collected', value: '', note: first.note,
  });
  const changed = { ...previous, metric: 'visits', start: '', end: '不正', zone: '+05:45', status: 'final', value: '0' };
  assert.deepEqual(buildOutcome(scope, accepted, changed, first), {
    operation: 'record_outcome', scope, request_id: id(43), implementation_id: accepted.implementation_id,
    outcome_id: first.outcome_id, expected_revision: 1, metric: first.metric, period,
    observation_status: 'observed', finality: 'final', value: 0, note: first.note,
  });
  assert.equal(typeof buildOutcome(scope, another, changed, first), 'string');
  assert.equal(random.mock.callCount(), 1);
  assert.equal(startOutcome(corrected).value, '0');
});

test('端末時計が観測終了より遅れていても新規と訂正を妨げない', t => {
  t.mock.method(Date, 'now', () => Date.parse(period.end_at) - 1);
  const created = buildOutcome(scope, accepted, edit);
  assert.equal(created.period.end_at, period.end_at);
  const precise = buildOutcome(scope, accepted, { ...edit, endSeconds: '00.000001' });
  assert.equal(precise.period.end_at, '2025-02-03T10:00:00.000001+09:00');
  const correction = buildOutcome(scope, accepted, { ...startOutcome(first), note: '訂正後' }, first);
  assert.deepEqual(correction.period, first.period);
  assert.equal(correction.expected_revision, first.revision);
  assert.equal(correction.note, '訂正後');
});

test('実施日時に満たない開始、無効な暦日や時差、数値と注記を拒否する', t => {
  const random = t.mock.method(crypto, 'randomUUID', () => id(44));
  for (const change of [
    { start: '2025-02-02T00:00' }, { start: edit.end },
    { start: '2025-02-02T24:00' },
    { start: '2025-02-02T00:01:00' }, { start: '0001-01-01T00:00' },
    { zone: '+14:01' }, { zone: '-00:00' }, { zone: 'Asia/Tokyo' }, { zone: '+9:00' },
    { value: '' }, { value: '1e1' }, { value: '-1' }, { value: '1.5' }, { value: '2147483648' },
    { note: '\u3000' }, { note: '注記\0' }, { note: '📝'.repeat(2001) },
  ]) {
    assert.equal(typeof buildOutcome(scope, accepted, { ...edit, ...change }), 'string', JSON.stringify(change));
  }
  assert.equal(typeof buildOutcome(scope, held, edit), 'string');
  assert.equal(random.mock.callCount(), 0);
  const leap = { ...edit, start: '2028-02-29T00:00', end: '2028-03-01T00:00', zone: '+00:00' };
  assert.equal(typeof buildOutcome(scope, accepted, { ...leap, start: '2028-02-30T00:00', end: '2028-03-02T00:00' }), 'string');
  const largest = buildOutcome(scope, accepted, { ...leap, value: '2147483647', note: '📝'.repeat(2000) });
  assert.equal(largest.value, 2147483647);
  for (const status of ['not_collected', 'failed', 'missing']) {
    const request = buildOutcome(scope, accepted, { ...edit, status, value: '前回の入力' });
    assert.deepEqual([request.observation_status, request.finality, request.value], [status, null, null]);
  }
});

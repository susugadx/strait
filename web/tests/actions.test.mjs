import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  actionClock, actionTimeLabel, buildAction, dueActionGroups, dueActions, dueActionsForWork, implementationOutcomes, isDue,
  outcomeCorrection, reviewTime, startAction, validActionNote,
} from '../src/actions.ts';
import { recordAction } from '../src/api.ts';
import { isId } from '../src/contract.ts';
import { parseOutcomes } from '../src/outcomes.ts';

const scope = { business_id: crypto.randomUUID(), work_id: crypto.randomUUID(), purpose: 'client_operations' };
const original = { artifact_id: crypto.randomUUID(), revision: 1 };
const revised = { ...original, revision: 2 };
const target = crypto.randomUUID();
const hold = { ...original, action_id: target, disposition: 'deferred' };
const sheet = {
  scope, canRecordAction: true, drafts: [{ ...original, actions: [[hold]] }, { ...revised, actions: [] }],
};
const now = new Date(2026, 11, 22, 12, 30).getTime();
const edit = { ...startAction(target), note: '受付の導線を変更', performed: '2026-12-22T12:30', review: '2026-12-29T12:30' };

test('新規は施策ごとにIDを割り当て、保留に追記した場合は同じ版と施策を使う', () => {
  const request = buildAction(sheet, original, target, edit, now);
  assert.ok(isId(request.request_id));
  assert.deepEqual(request, {
    operation: 'record_action', scope, request_id: request.request_id, ...original, action_id: target,
    disposition: 'accepted', note: edit.note, performed_at: new Date(now).toISOString(),
    review_at: new Date(2026, 11, 29, 12, 30).toISOString(),
  });
  const fresh = buildAction(sheet, original, 'new', edit, now);
  assert.ok(isId(fresh.action_id));
  assert.notEqual(request.request_id, fresh.request_id);
  assert.notEqual(target, fresh.action_id);
  const holdEdit = { ...edit, disposition: startAction('new').disposition, deadline: '2026-12-23T12:30' };
  const deferred = buildAction(sheet, original, 'new', holdEdit, now);
  assert.notEqual(fresh.action_id, deferred.action_id);
  assert.equal(deferred.performed_at, null);
  assert.equal(deferred.review_at, new Date(2026, 11, 23, 12, 30).toISOString());
  assert.equal(typeof buildAction(sheet, original, 'new', { ...holdEdit, deadline: '' }, now), 'string');
  const switched = { ...holdEdit, disposition: 'accepted', review: '' };
  assert.equal(typeof buildAction(sheet, original, 'new', switched, now), 'string');
  for (const id of [target, 'new']) {
    const skipped = buildAction(sheet, original, id, { ...edit, disposition: 'rejected' }, now);
    assert.equal(skipped.performed_at, null);
    assert.equal(skipped.review_at, null);
  }
});

test('最新版への自動転記、別施策、終端後の変更、再保留、権限なしの新規・追記を拒否', () => {
  const completed = { ...sheet, drafts: [{ ...original, actions: [[hold, { ...hold, disposition: 'rejected' }]] }] };
  for (const [work, version, id] of [
    [sheet, revised, target], [sheet, original, crypto.randomUUID()], [sheet, { ...original, revision: 3 }, 'new'],
    [completed, original, target], [{ ...sheet, canRecordAction: false }, original, target],
    [{ ...sheet, canRecordAction: false }, original, 'new'],
  ]) assert.equal(typeof buildAction(work, version, id, edit, now), 'string');
  assert.equal(typeof buildAction(sheet, original, target, { ...edit, disposition: 'deferred' }, now), 'string');
  assert.equal(typeof buildAction(completed, original, 'new', edit, now), 'object');
});

test('判断のメモはUnicodeコードポイントで数え、日時は存在・前後関係・現在時刻を確認', () => {
  for (const size of [1999, 2000, 2001]) assert.equal(validActionNote('📝'.repeat(size)), size <= 2000);
  for (const change of [
    { note: '\u0085　' }, { note: '制御\0文字' }, { note: '文'.repeat(2001) },
    { performed: '' }, { performed: '2026-12-22T12:31' }, { review: '2026-12-21T12:30' },
    { review: edit.performed }, { review: '2027-02-29T12:30' }, { review: '' },
    { disposition: 'deferred', deadline: '' }, { disposition: 'deferred', deadline: '0000-12-31T12:30' },
  ]) assert.equal(typeof buildAction(sheet, original, 'new', { ...edit, ...change }, now), 'string');
  assert.equal(typeof buildAction(sheet, original, target, edit, now), 'object');
});

test('現地の時分は秒を含む時差でも使え、夏時間で存在しない入力は拒否する', () => {
  const tz = process.env.TZ ?? Intl.DateTimeFormat().resolvedOptions().timeZone;
  try {
    process.env.TZ = 'Europe/Paris';
    const hold = { ...startAction('new'), note: edit.note, deadline: '1900-01-01T12:00' };
    const result = buildAction(sheet, original, 'new', hold, now);
    assert.equal(result.review_at, new Date(hold.deadline).toISOString());
    const gap = { ...hold, deadline: '2026-03-29T02:30' };
    assert.equal(typeof buildAction(sheet, original, 'new', gap, now), 'string');
  } finally {
    process.env.TZ = tz;
  }
});

test('履歴の時刻はマイクロ秒を保ち、期日到来は直前のミリ秒で表示しない', () => {
  const clock = actionClock('UTC');
  for (const [stamp, firstDue] of [
    ['1970-01-01T00:00:00.123456Z', 124],
    ['1970-01-01T09:00:00.123000+09:00', 123],
    ['1970-01-01T00:00:00.000001Z', 1],
    ['1969-12-31T23:59:59.999999Z', 0],
    ['1969-12-31T23:59:59.9Z', -100],
    ['9999-12-31T23:59:59.999999Z', Date.parse('9999-12-31T23:59:59Z') + 1000],
  ]) {
    const history = [{ ...hold, review_at: stamp }];
    assert.equal(reviewTime(history), firstDue);
    assert.equal(isDue(history, firstDue - 1), false);
    assert.equal(isDue(history, firstDue), true);
  }
  assert.match(actionTimeLabel(clock, '2026-12-22T12:30:00.123456Z'), /\.123456/);
  assert.match(actionTimeLabel(clock, '2026-12-22T12:30:00.000001Z'), /\.000001/);
});

test('期日一覧は選択版の最終判断だけを示し、古い保留期限と見送りを除く', () => {
  const arrived = '2026-12-22T12:29:00Z';
  const deadline = '2026-12-22T12:30:00.000001Z';
  const deferred = { ...hold, review_at: arrived };
  const accepted = { ...deferred, disposition: 'accepted', review_at: deadline, implementation_id: crypto.randomUUID() };
  const another = { ...deferred, action_id: crypto.randomUUID(), review_at: deadline };
  const closed = { ...deferred, action_id: crypto.randomUUID() };
  const rejected = { ...closed, disposition: 'rejected', review_at: null };
  const histories = [[deferred, accepted], [another], [closed, rejected]];
  const edge = Date.parse(deadline);
  assert.deepEqual(dueActions(histories, [], edge), []);
  assert.deepEqual(dueActions(histories, [], edge + 1), [
    { event: accepted, results: {} }, { event: another, results: {} },
  ]);
  assert.deepEqual(dueActions([[deferred]], [], edge), [{ event: deferred, results: {} }]);
});

test('期日は時差とマイクロ秒を反映して古い順に並び、同時刻では履歴順を保つ', () => {
  const event = review_at => ({ ...hold, action_id: crypto.randomUUID(), review_at });
  const later = event('2026-12-22T23:30:00.000002Z');
  const first = event('2026-12-23T08:30:00.000001+09:00');
  const same = event('2026-12-22T18:30:00.000001-05:00');
  const histories = Object.freeze([Object.freeze([later]), Object.freeze([first]), Object.freeze([same])]);
  const edge = Date.parse(later.review_at);
  assert.deepEqual(dueActions(histories, [], edge), []);
  assert.deepEqual(dueActions(histories, [], edge + 1).map(item => item.event), [first, same, later]);
  assert.deepEqual(histories.map(history => history[0]), [later, first, same]);
});

test('仕事全体の期日は同名の施策も原稿・報告IDと版を保ち、最終判断と観測の最新版で一度ずつ選ぶ', () => {
  const earlier = '2026-12-22T12:29:00Z';
  const at = '2026-12-22T12:30:00.000001Z';
  const end = Date.parse(at);
  const action = (version, review_at) => ({
    ...version, action_id: crypto.randomUUID(), disposition: 'deferred', review_at, note: '共通の施策名',
  });
  const before = action(original, earlier);
  const old = { ...before, disposition: 'accepted', implementation_id: crypto.randomUUID(), review_at: at };
  const current = action(revised, earlier);
  const other = {
    ...action({ artifact_id: crypto.randomUUID(), revision: 1 }, '2026-12-22T21:30:00.000001+09:00'),
    disposition: 'accepted', implementation_id: crypto.randomUUID(),
  };
  const rejected = { ...action(revised, earlier), disposition: 'rejected', review_at: null };
  const omitted = { ...action(revised, at), disposition: 'accepted', implementation_id: crypto.randomUUID() };
  const missed = {
    implementation_id: old.implementation_id, outcome_id: crypto.randomUUID(), revision: 1,
    observation_status: 'missing', finality: null, value: null,
  };
  const zero = { ...missed, revision: 2, observation_status: 'observed', finality: 'final', value: 0 };
  const work = {
    drafts: [
      { ...original, actions: [[before, old]] },
      { ...revised, actions: [[current], [rejected], [omitted]] },
      { artifact_id: other.artifact_id, revision: other.revision, actions: [[other]] },
    ],
    outcomes: [zero, missed],
  };
  assert.deepEqual(dueActionsForWork(work, end), [{ event: current, results: {} }]);
  const grouped = dueActionGroups(dueActionsForWork(work, end + 1));
  assert.deepEqual(grouped.all.map(row => row.event), [current, old, omitted, other]);
  assert.deepEqual(grouped.deferred.map(row => row.event), [current]);
  assert.deepEqual(grouped.unconfirmed, []);
  assert.deepEqual(grouped.unrecorded.map(row => row.event), [omitted, other]);
  assert.deepEqual(grouped.accepted[0], { event: old, results: { final: 1 } });
});

test('効果確認期日の結果は最後の判断の実施IDごとに最新版を数え、実測ゼロを残す', () => {
  const review_at = '2026-12-22T12:30:00Z';
  const accepted = { ...hold, disposition: 'accepted', review_at, implementation_id: crypto.randomUUID() };
  const empty = { ...accepted, action_id: crypto.randomUUID(), implementation_id: crypto.randomUUID() };
  const observation = (status, outcome_id = crypto.randomUUID()) => ({
    implementation_id: accepted.implementation_id, outcome_id, revision: 1,
    observation_status: status, finality: null, value: null,
  });
  const original = observation('not_collected');
  const correction = { ...original, revision: 2, observation_status: 'observed', finality: 'final', value: 0 };
  const provisional = { ...observation('observed'), finality: 'provisional', value: 0 };
  const otherVersion = { ...observation('failed'), implementation_id: crypto.randomUUID() };
  const firstMissing = observation('missing');
  const thenProvisional = { ...firstMissing, revision: 2, observation_status: 'observed', finality: 'provisional', value: 3 };
  const nowFailed = { ...firstMissing, revision: 3, observation_status: 'failed' };
  const outcomes = [
    correction, observation('failed'), original, otherVersion, observation('missing'), provisional,
    observation('not_collected'), observation('missing'), firstMissing, thenProvisional, nowFailed,
  ];
  assert.deepEqual(dueActions([[accepted], [empty]], outcomes, Date.parse(review_at)), [
    { event: accepted, results: { not_collected: 1, failed: 2, missing: 2, provisional: 1, final: 1 } },
    { event: empty, results: {} },
  ]);
});

test('結果の絞り込みは選択版で効果確認期日が来た施策を最新の観測で一度ずつ数える', () => {
  const review_at = '2026-12-22T12:30:00Z';
  const accepted = (fields = {}) => ({
    ...hold, action_id: crypto.randomUUID(), disposition: 'accepted', implementation_id: crypto.randomUUID(),
    note: '同じ名前の施策', review_at, ...fields,
  });
  const recorded = (event, observation_status, finality = null, value = null) => ({
    implementation_id: event.implementation_id, outcome_id: crypto.randomUUID(), revision: 1,
    observation_status, finality, value,
  });
  const confirm = outcome => ({ ...outcome, revision: 2, observation_status: 'observed', finality: 'final', value: 0 });
  const mixed = accepted();
  const unrecorded = accepted();
  const finalOnly = accepted();
  const future = accepted({ review_at: '2026-12-23T12:30:00Z' });
  const otherVersion = accepted({ revision: 2 });
  const held = { ...hold, review_at };
  const histories = [mixed, unrecorded, finalOnly, future, held].map(event => [event]);
  const correction = recorded(finalOnly, 'failed');
  const pending = [
    recorded(mixed, 'not_collected'), recorded(mixed, 'failed'),
    recorded(mixed, 'missing'), recorded(mixed, 'observed', 'provisional', 0),
  ];
  const existing = [
    // 旧版が後から届いても、最大の版を使う。
    confirm(correction), correction, recorded(mixed, 'observed', 'final', 0),
    recorded(future, 'missing'), recorded(otherVersion, 'missing'),
  ];
  const classify = results => dueActionGroups(dueActions(histories, results, Date.parse(review_at)));
  const events = rows => rows.map(row => row.event);
  for (const outcome of pending) {
    const groups = classify([...existing, outcome]);
    assert.deepEqual(events(groups.all), [mixed, unrecorded, finalOnly, held]);
    assert.deepEqual(events(groups.deferred), [held]);
    assert.deepEqual(events(groups.accepted), [mixed, unrecorded, finalOnly]);
    assert.deepEqual(events(groups.unrecorded), [unrecorded]);
    assert.deepEqual(events(groups.unconfirmed), [mixed]);
  }
  assert.deepEqual(events(classify([...existing, ...pending]).unconfirmed), [mixed]);

  // 再読込で未記録から暫定へ移り、混在していた観測がすべて確定すると絞り込みから外れる。
  const received = recorded(unrecorded, 'observed', 'provisional', 0);
  const updated = classify([...existing, ...pending, ...pending.map(confirm), received]);
  assert.deepEqual(events(updated.unrecorded), []);
  assert.deepEqual(events(updated.unconfirmed), [unrecorded]);
  assert.deepEqual(events(updated.accepted), [mixed, unrecorded, finalOnly]);
});

test('同時刻の訂正も版で選び、同一実施と観測の確定値だけを精密に比較する', () => {
  const implementation_id = crypto.randomUUID();
  const stamp = '2026-12-22T12:30:00.000001Z';
  const accepted = { ...hold, disposition: 'accepted', performed_at: '2026-12-21T12:30:00Z', implementation_id };
  const unrelated = { ...accepted, implementation_id: crypto.randomUUID(), action_id: crypto.randomUUID() };
  const old = {
    implementation_id, outcome_id: crypto.randomUUID(), revision: 1, kind: 'supported_business_result',
    metric: 'receptions', unit: 'count', observed_at: stamp, note: '架空の受付を集計。',
    period: { start_at: accepted.performed_at, end_at: stamp, time_zone: '+00:00' },
    measurement_run_id: crypto.randomUUID(), source_id: crypto.randomUUID(), source_revision: 1,
    observation_status: 'observed', finality: 'final', value: 2147483647,
  };
  const newCount = { ...old, revision: 2, value: 0 };
  const revisedSource = { ...newCount, revision: 3, source_revision: 2 };
  const independent = { ...old,
    implementation_id: unrelated.implementation_id, outcome_id: crypto.randomUUID(),
  };
  const history = parseOutcomes([old, independent, newCount, revisedSource], scope.purpose, [accepted, unrelated]);
  assert.ok(history);
  const { latest } = implementationOutcomes(history, implementation_id);
  const newest = latest.get(old.outcome_id);
  assert.equal(newest, revisedSource);
  assert.equal(outcomeCorrection(old, newest).delta, -2147483647);
  assert.deepEqual(outcomeCorrection(old, newest).changes, { status: false, count: true, source: true, note: false });
  assert.deepEqual(outcomeCorrection(newCount, newest), {
    latest: revisedSource, before: 'final', after: 'final', delta: 0,
    changes: { status: false, count: false, source: true, note: false },
  });
  const revisedAgain = { ...revisedSource, revision: 4, value: old.value };
  assert.equal(outcomeCorrection(newCount, revisedAgain).delta, 2147483647);
  assert.equal(outcomeCorrection(revisedSource, newCount), undefined);
  assert.equal(outcomeCorrection(revisedSource, revisedSource), undefined);
  assert.equal(outcomeCorrection(old, { ...newCount, outcome_id: independent.outcome_id }), undefined);
  assert.equal(outcomeCorrection(old, { ...newCount, implementation_id: unrelated.implementation_id }), undefined);
});

test('未取得・取得失敗・欠測・暫定と確定ゼロを区別し、確定状態だけの訂正も示す', () => {
  const before = { implementation_id: crypto.randomUUID(), outcome_id: crypto.randomUUID(), revision: 1,
    observation_status: 'observed', finality: 'final', value: 0, note: '確認した。' };
  const final = { ...before, revision: 2, note: '今の資料も確認した。' };
  for (const observation_status of ['not_collected', 'failed', 'missing']) {
    const unavailable = { ...before, observation_status, finality: null, value: null };
    const compared = outcomeCorrection(unavailable, final);
    assert.equal(compared.before, observation_status);
    assert.equal(compared.after, 'final');
    assert.equal(compared.delta, null);
    assert.deepEqual(compared.changes, { status: true, count: true, source: false, note: true });
    assert.equal(outcomeCorrection(before, { ...unavailable, revision: 2 }).delta, null);
  }
  const provisional = { ...before, finality: 'provisional' };
  const confirmed = outcomeCorrection(provisional, { ...before, revision: 2 });
  assert.equal(confirmed.delta, null);
  assert.deepEqual(confirmed.changes, { status: true, count: false, source: false, note: false });
  assert.equal(outcomeCorrection(before, { ...provisional, revision: 2 }).delta, null);
});

test('時差で紀元をまたぐ場合も保存した年と秒の端数を取り違えない', () => {
  const clock = actionClock('America/New_York');
  const first = actionTimeLabel(clock, '0001-01-01T00:00:00Z');
  const later = actionTimeLabel(clock, '0002-01-01T00:00:00Z');
  assert.match(first, /紀元前/);
  assert.doesNotMatch(later, /紀元前/);
  assert.match(actionTimeLabel(clock, '0001-01-01T00:00:00.123456Z'), /紀元前.*\.123456/);
  assert.match(actionTimeLabel(actionClock('Asia/Tokyo'), '0001-01-01T00:00:00Z'), /西暦/);
});

test('夏時間の終了日には同じ現地時刻の実施と効果確認を時差で区別する', () => {
  const clock = actionClock('America/New_York');
  const earlier = new Date('2026-11-01T01:30:00-04:00');
  const later = new Date('2026-11-01T01:30:00-05:00');
  assert.equal(later.getTime() - earlier.getTime(), 3600000);
  assert.notEqual(clock.format(earlier), clock.format(later));
  const offset = date => clock.formatToParts(date).find(part => part.type === 'timeZoneName').value;
  assert.match(offset(earlier), /04:00/);
  assert.match(offset(later), /05:00/);
});

test('編集中にタイムゾーンが変わった日時は再確認し、見送りには日時を使わない', () => {
  const tz = process.env.TZ ?? Intl.DateTimeFormat().resolvedOptions().timeZone;
  try {
    process.env.TZ = 'Asia/Tokyo';
    const hold = { ...startAction('new'), note: edit.note, deadline: '2026-12-22T12:30' };
    const accepted = { ...hold, disposition: 'accepted', performed: hold.deadline, review: edit.review };
    const time = Date.parse('2026-12-23T12:30:00Z');
    assert.equal(buildAction(sheet, original, 'new', hold, time).review_at, '2026-12-22T03:30:00.000Z');
    process.env.TZ = 'UTC';
    for (const changed of [hold, accepted]) {
      assert.equal(typeof buildAction(sheet, original, 'new', changed, time), 'string');
    }
    assert.equal(buildAction(sheet, original, 'new', { ...accepted, disposition: 'rejected' }, time).review_at, null);
    const local = { ...startAction('new'), note: hold.note, deadline: hold.deadline };
    assert.equal(buildAction(sheet, original, 'new', local, time).review_at, '2026-12-22T12:30:00.000Z');
  } finally {
    process.env.TZ = tz;
  }
});

test('専用の送信先に同じ内容で再送し、別の仕事・版・施策の受領やサーバーの詳細を使わない', async t => {
  const request = buildAction(sheet, original, target, edit, now);
  const result = { ...original, scope, operation: request.operation, action_id: target, request_id: request.request_id };
  const mismatches = [
    { operation: 'save_draft' }, { request_id: crypto.randomUUID() }, { action_id: crypto.randomUUID() },
    { artifact_id: crypto.randomUUID() }, { revision: 2 }, { scope: { ...scope, purpose: 'acquisition' } },
    { scope: { ...scope, work_id: crypto.randomUUID() } }, { scope: { ...scope, business_id: crypto.randomUUID() } },
  ];
  const replies = [
    ...mismatches.map(change => ({ status: 'ok', result: { ...result, ...change } })),
    { status: 'error', code: 'denied', message: '架空の非公開値' }, { status: 'ok', result },
  ];
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(path, '/api/action');
    assert.equal(options.redirect, 'error');
    assert.equal(options.credentials, 'omit');
    assert.deepEqual(JSON.parse(options.body), request);
    return Response.json(replies.shift());
  });
  const send = () => recordAction('d3'.repeat(32), request);
  for (const _ of mismatches) await assert.rejects(send(), { code: 'unavailable' });
  await assert.rejects(send(), { code: 'denied', message: 'denied' });
  await send();
  assert.equal(replies.length, 0);
});

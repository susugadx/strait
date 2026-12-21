import assert from 'node:assert/strict';
import { test } from 'node:test';
import { actionClock, actionTimeLabel, buildAction, isDue, reviewTime, startAction, validActionNote } from '../src/actions.ts';
import { recordAction } from '../src/api.ts';
import { isId } from '../src/contract.ts';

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

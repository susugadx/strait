import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ApiError } from '../src/api.ts';
import { adjacentFileDay, fileRevision, isFileDayInPeriod, readFileReport } from '../src/file-report.ts';
import { correctionDifference, readFileRevisions, revisionDayGroups, revisionDaysForDetail } from '../src/file-revisions.ts';

const token = '00'.repeat(32);
const scope = {
  business_id: '00000000-0000-4000-8000-000000000001',
  purpose: 'acquisition',
  work_id: '00000000-0000-4000-8000-000000000002',
};
const source = '00000000-0000-4000-8000-000000000003';
const missing = { value: null, finality: null };
const count = (value, finality = 'final') => ({ value, finality });
const detail = (label, value, finality) => ({ label, cell: count(value, finality) });
const row = (day, total, details = [], impressions = null) => ({ day, total, impressions, details });

function response(revision = 1) {
  const days = revision === 1 ? [
    row('2024-02-28', count('9', 'provisional'), [detail('架空の検索語', '4', 'provisional')]),
    row('2024-02-29', count('0', 'provisional')),
    row('2024-03-01', missing),
  ] : [
    row('2024-02-28', count('6'), [detail('架空の検索語', '4')]),
    row('2024-02-29', missing),
  ];
  return {
    operation: 'read_file_report', scope: { ...scope }, acquired_at: '2024-03-02T08:03:12.000001Z',
    available_at: '2024-03-02T08:03:12.000002Z',
    report: { format: 1, source_id: source, revision, medium: 'search_console', property_id: '架空の集客サイト',
      region: 'JP', period_start: '2024-02-28', period_end: '2024-03-01', days },
  };
}

function mockApi(t) {
  const replies = [];
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (path, request) => {
    calls.push([path, request]);
    const reply = replies.shift();
    if (reply instanceof Error) throw reply;
    return Response.json(reply);
  });
  return {
    calls,
    respond: (...results) => replies.push(...results.map(result => ({ status: 'ok', result }))),
    reject: code => replies.push({ status: 'error', code }),
    disconnect: () => replies.push(new TypeError('通信失敗')),
    read: (medium = 'search_console', revision) => readFileReport(token, scope, medium, revision, new AbortController().signal),
    compare: (medium = 'search_console', revision = 1, signal = new AbortController().signal) =>
      readFileRevisions(token, scope, medium, revision, signal),
  };
}

test('最新版と指定版を照会し、暫定・確定・実測ゼロ・欠測・日付行なしを区別する', async t => {
  const api = mockApi(t);
  api.respond(response(2));
  const current = await api.read();
  api.respond(response());
  const original = await api.read('search_console', 1);

  assert.equal(current.report.revision, 2);
  assert.equal(current.report.days[0].total.value, '6');
  assert.deepEqual(current.report.days[1].total, missing);
  assert.equal(current.report.days.some(item => item.day === '2024-03-01'), false);
  assert.deepEqual(original.report.days.map(item => item.total), [count('9', 'provisional'), count('0', 'provisional'), missing]);
  assert.equal(original.report.days[0].details[0].cell.value, '4');
  assert.equal(original.report.source_id, source);
  assert.equal(original.acquired_at, '2024-03-02T08:03:12.000001Z');
  assert.equal(original.available_at, '2024-03-02T08:03:12.000002Z');

  const requests = api.calls.map(([path, request]) => {
    assert.equal(path, '/api/file-report');
    assert.equal(request.method, 'POST');
    assert.equal(request.headers.Authorization, `Bearer ${token}`);
    return JSON.parse(request.body);
  });
  const latest = { operation: 'read_file_report', scope, medium: 'search_console' };
  assert.deepEqual(requests, [latest, { ...latest, revision: 1 }]);
});

test('媒体に応じた表示回数、総計行なし、明細順とi64上限を保持する', async t => {
  const api = mockApi(t);
  const search = response();
  search.report.days = [row('2024-02-29', count('0', 'provisional'), [], count('9223372036854775807', 'provisional'))];
  api.respond(search);
  assert.deepEqual((await api.read()).report, search.report);

  const ga4 = response();
  ga4.report.medium = 'ga4';
  ga4.report.days = [row('2024-02-28', null, [
    detail('<em>架空</em>', '0'), detail('https://example.invalid/', '9'), detail('\uE000', '1'), detail('𠀀', '9223372036854775807'),
  ])];
  api.respond(ga4);
  assert.deepEqual((await api.read('ga4')).report, ga4.report);
});

test('版の入力と観測日の移動は範囲内に限る', () => {
  assert.equal(fileRevision('1'), 1);
  assert.equal(fileRevision('2147483647'), 2147483647);
  for (const input of ['', '0', '01', '2147483648', '1.0', '+1', '-1', ' 1', '１', '1e1']) {
    assert.equal(fileRevision(input), undefined, input);
  }
  const { report } = response(2);
  assert.equal(adjacentFileDay(report, '2024-02-28', -1), undefined);
  assert.equal(adjacentFileDay(report, '2024-02-28', 1), '2024-02-29');
  assert.equal(adjacentFileDay(report, '2024-02-29', 1), '2024-03-01');
  assert.equal(adjacentFileDay(report, '2024-03-01', -1), '2024-02-29');
  assert.equal(adjacentFileDay(report, '2024-03-01', 1), undefined);
  assert.equal(isFileDayInPeriod(report, '2024-03-01'), true);
  assert.equal(isFileDayInPeriod(report, '2024-02-30'), false);
});

test('異なる仕事・媒体・版や不整合な値は共通の表示不可になる', async t => {
  const api = mockApi(t);
  const badResponses = [
    ['仕事違い', result => { result.scope.work_id = source; }],
    ['目的違い', result => { result.scope.purpose = 'client_operations'; }],
    ['操作違い', result => { result.operation = 'read_work'; }],
    ['媒体違い', result => { result.report.medium = 'ga4'; }],
    ['版違い', result => { result.report.revision = 2; }],
    ['余分な項目', result => { result.report.extra = true; }],
    ['観測日の逆順', result => { result.report.days.reverse(); }],
    ['観測日の重複', result => { result.report.days[1].day = result.report.days[0].day; }],
    ['観測期間外', result => { result.report.days[0].day = '2024-02-27'; }],
    ['日付行が0件', result => { result.report.days = []; }],
    ['期間が長すぎる', result => { result.report.period_start = '2000-01-01'; }],
    ['不正な暦日', result => { result.report.period_end = '2024-02-30'; }],
    ['観測期間内の取得', result => { result.acquired_at = '2024-03-01T23:59:59.999999Z'; }],
    ['取得よりも先に利用開始', result => { result.available_at = '2024-03-02T08:03:12.000000Z'; }],
    ['マイクロ秒に満たない時刻', result => { result.acquired_at = '2024-03-02T08:03:12.1Z'; }],
    ['件数が数値', result => { result.report.days[0].total = count(9); }],
    ['不正なゼロ', result => { result.report.days[1].total = count('00'); }],
    ['i64の範囲外', result => { result.report.days[0].total = count('9223372036854775808'); }],
    ['確度付きの欠測', result => { result.report.days[0].total = count(null); }],
    ['明細より少ない総計', result => { result.report.days[0].total = count('3', 'provisional'); }],
    ['日をまたいだ確度の混在', result => { result.report.days[1].total = count('0'); }],
    ['明細の確度違い', result => { result.report.days[0].details[0].cell = count('4'); }],
    ['明細の重複', result => { result.report.days[0].details.push(detail('架空の検索語', '1', 'provisional')); }],
    ['総計も明細も行なし', result => { result.report.days[1].total = null; }],
    ['検索表示列の混在', result => { result.report.days[1].impressions = count('20'); }],
    ['検索表示とクリックの確度不一致', result => {
      result.report.days = [row('2024-02-29', count('1'), [], count('2', 'provisional'))];
    }],
    ['制御文字のある出典名', result => { result.report.property_id = '架空\u0000'; }],
    ['不正なUnicodeスカラーの明細名', result => { result.report.days[0].details[0].label = '\uD800'; }],
  ];
  for (const [name, change] of badResponses) {
    const bad = response();
    change(bad);
    api.respond(bad);
    await assert.rejects(api.read('search_console', 1), { name: 'Error', code: 'unavailable' }, name);
  }
  const ga4 = response();
  ga4.report.medium = 'ga4';
  ga4.report.days = [row('2024-02-29', count('0'), [], count('0'))];
  api.respond(ga4);
  await assert.rejects(api.read('ga4'), { code: 'unavailable' });
  api.respond(response());
  assert.equal((await api.read('search_console', 1)).report.revision, 1);
});

test('仕事の閲覧拒否と実績だけの表示不可を区別できる', async t => {
  const api = mockApi(t);
  for (const code of ['denied', 'unavailable']) {
    api.reject(code);
    await assert.rejects(api.read(), error => error instanceof ApiError && error.code === code);
  }
});

test('版比較は指定版と最新を順に照会し、総計・確度・日付行の有無を保つ', async t => {
  const api = mockApi(t);
  api.respond(response(), response(2));
  const { changes } = await api.compare();
  const request = { operation: 'read_file_report', scope, medium: 'search_console' };
  assert.deepEqual(api.calls.map(([path, init]) => {
    assert.equal(path, '/api/file-report');
    assert.equal(init.headers.Authorization, `Bearer ${token}`);
    return JSON.parse(init.body);
  }), [{ ...request, revision: 1 }, request]);
  assert.deepEqual(changes.map(day => [day.day, day.before?.total, day.after?.total]), [
    ['2024-02-28', count('9', 'provisional'), count('6')],
    ['2024-02-29', count('0', 'provisional'), missing],
    ['2024-03-01', missing, undefined],
  ]);
  assert.deepEqual(changes[0].details, [
    { label: '架空の検索語', before: count('4', 'provisional'), after: count('4') },
  ]);
});

test('同日の訂正差は確定した実測値で大きな件数の正負とゼロを保つ', () => {
  const max = count('9223372036854775807');
  const zero = count('0');
  assert.equal(correctionDifference(zero, max), 9223372036854775807n);
  assert.equal(correctionDifference(max, zero), -9223372036854775807n);
  assert.equal(correctionDifference(zero, zero), 0n);
  assert.equal(correctionDifference(max, max), 0n);
});

test('訂正差を出せない場合は両版の暫定・欠測・欠落をそれぞれ保つ', () => {
  const zero = count('0');
  const provisional = count('0', 'provisional');
  assert.deepEqual(correctionDifference(provisional, zero), { before: 'provisional', after: null });
  assert.deepEqual(correctionDifference(zero, provisional), { before: null, after: 'provisional' });
  assert.deepEqual(correctionDifference(provisional, missing), { before: 'provisional', after: 'missing' });
  assert.deepEqual(correctionDifference(missing, null), { before: 'missing', after: 'absent' });
  assert.deepEqual(correctionDifference(null, missing), { before: 'absent', after: 'missing' });
  assert.deepEqual(correctionDifference(null, null), { before: 'absent', after: 'absent' });
});

function groupedDates(revisions) {
  return Object.fromEntries(revisionDayGroups(revisions).map(({ kind, days }) => [kind, days.map(row => row.day)]));
}

test('変更日数は区分ごとに日付を1回だけ数え、確度だけの変更・欠測・行の削除を含める', async t => {
  const api = mockApi(t);
  const a = response();
  const b = response(2);
  a.report.days[0].details.push(detail('別の検索語', '0', 'provisional'));
  b.report.days[0] = row('2024-02-28', count('9'), [detail('別の検索語', '0'), detail('架空の検索語', '4')]);
  api.respond(a, b);
  const revisions = await api.compare();
  assert.deepEqual(groupedDates(revisions), {
    all: ['2024-02-28', '2024-02-29', '2024-03-01'],
    total: ['2024-02-28', '2024-02-29', '2024-03-01'],
    impressions: [], details: ['2024-02-28'],
  });
  assert.equal(revisions.changes[0].details.length, 2);
  assert.equal(api.calls.length, 2);
});

test('検索表示だけの訂正と日付行の追加を区別し、64ビット整数の差を消さない', async t => {
  const api = mockApi(t);
  const a = response();
  const b = response(3);
  a.report.days = [row('2024-03-01', count('0'), [], count('9223372036854775806'))];
  b.report.days = [row('2024-02-29', missing, [], missing),
    row('2024-03-01', count('0'), [], count('9223372036854775807'))];
  api.respond(a, b);
  const revisions = await api.compare();
  const { changes } = revisions;
  assert.deepEqual(groupedDates(revisions), {
    all: ['2024-02-29', '2024-03-01'], total: ['2024-02-29'],
    impressions: ['2024-02-29', '2024-03-01'], details: [],
  });
  assert.deepEqual(changes.map(day => [day.day, day.totalChanged, day.impressionsChanged, day.details.length]), [
    ['2024-02-29', true, true, 0], ['2024-03-01', false, true, 0],
  ]);
  assert.equal(changes[0].before, undefined);
  assert.deepEqual(changes[0].after.impressions, missing);
  assert.equal(correctionDifference(changes[1].before.impressions, changes[1].after.impressions), 1n);
});

test('GA4 は明細名で照合し、順番・同版と別版・総計行なし・明細だけの訂正を区別する', async t => {
  const api = mockApi(t);
  const a = response();
  a.report.medium = 'ga4';
  a.report.days = [row('2024-02-29', null, [detail('/例', '0'), detail('/例2', '9')])];
  const b = structuredClone(a);
  b.report.days[0].details.reverse();
  for (const revision of [1, 2]) {
    b.report.revision = revision;
    api.respond(a, b);
    const result = await api.compare('ga4');
    assert.equal(result.latest.report.revision, revision);
    assert.deepEqual(result.changes, []);
    assert.deepEqual(groupedDates(result), { all: [], total: [], details: [] });
  }
  b.report.days[0].details = [detail('/例2', '9'), { label: '/例3', cell: missing }];
  api.respond(a, b);
  const revisions = await api.compare('ga4');
  assert.deepEqual(groupedDates(revisions), { all: ['2024-02-29'], total: [], details: ['2024-02-29'] });
  const [day] = revisions.changes;
  assert.equal(day.totalChanged, false);
  assert.equal(day.after.total, null);
  assert.deepEqual(day.details, [
    { label: '/例', before: count('0'), after: null }, { label: '/例3', before: null, after: missing },
  ]);
});

test('検索語の訂正日は同じ値の確度変更と欠測行の消失を含み、似た名前や変更のない日は除く', async t => {
  const api = mockApi(t);
  const [first, second, third] = ['2024-02-28', '2024-02-29', '2024-03-01'];
  const label = '架空の検索語';
  const unknown = { label, cell: missing };
  const a = response();
  const b = response(2);
  a.report.days = [
    row(first, count('9', 'provisional'), [detail(label, '0', 'provisional')]),
    row(second, count('1', 'provisional'), [unknown, detail(label + '別', '1', 'provisional')]),
    row(third, null, [unknown]),
  ];
  b.report.days = [
    row(first, count('9'), [detail(label, '0'), detail('別' + label, '1')]),
    row(second, count('2'), [unknown, detail(label + '別', '2')]),
  ];
  api.respond(a, b);
  const revisions = await api.compare();
  const selected = revisionDaysForDetail(revisions, label);

  assert.deepEqual(selected.map(({ day, details }) => [day, details]), [
    [first, [{ label, before: count('0', 'provisional'), after: count('0') }]],
    [third, [{ label, before: missing, after: null }]],
  ]);
  assert.equal(selected[1].after, undefined);
  assert.deepEqual(revisionDaysForDetail(revisions, label + '別').map(({ day }) => day), [second]);
  assert.deepEqual(revisionDaysForDetail(revisions, '検索語'), []);
  assert.deepEqual(revisions.changes.map(({ details }) => details.length), [2, 1, 1]);
  assert.equal(api.calls.length, 2);
});

test('GA4 の同じページが別々の日に追加・消失しても実測ゼロと行なしを保つ', async t => {
  const api = mockApi(t);
  const a = response();
  const b = response(2);
  a.report.medium = b.report.medium = 'ga4';
  a.report.days = [
    row('2024-02-28', count('2'), [detail('/案内', '0'), detail('/案内別', '2')]),
    row('2024-02-29', count('1'), [detail('/別/案内', '1')]),
    row('2024-03-01', count('0')),
  ];
  b.report.days = [
    row('2024-02-28', count('1'), [detail('/案内別', '1')]),
    row('2024-02-29', count('0'), [detail('/別/案内', '0')]),
    row('2024-03-01', count('0'), [detail('/案内', '0')]),
  ];
  api.respond(a, b);
  const revisions = await api.compare('ga4');
  assert.deepEqual(revisionDaysForDetail(revisions, '/案内').map(({ day, details }) => [day, details]), [
    ['2024-02-28', [{ label: '/案内', before: count('0'), after: null }]],
    ['2024-03-01', [{ label: '/案内', before: null, after: count('0') }]],
  ]);
  assert.deepEqual(groupedDates(revisions), {
    all: ['2024-02-28', '2024-02-29', '2024-03-01'],
    total: ['2024-02-28', '2024-02-29'], details: ['2024-02-28', '2024-02-29', '2024-03-01'],
  });
  assert.equal(api.calls.length, 2);
});

test('照会の条件違い・版逆行・同版の不整合は版比較に使わない', async t => {
  const api = mockApi(t);
  for (const [name, change] of [
    ['仕事', r => { r.scope.work_id = source; }],
    ['媒体', r => { r.report.medium = 'ga4'; }],
    ['対象', r => { r.report.property_id = '別サイト'; }],
    ['地域', r => { r.report.region = 'US'; }],
    ['出典', r => { r.report.source_id = scope.work_id; }],
    ['開始日', r => { r.report.period_start = '2024-02-27'; }],
    ['終了日', r => { r.report.period_end = '2024-02-29'; }],
    ['版逆行', r => { r.report.revision = 1; }],
    ['同版の値', r => { r.report.days[0].total = count('7'); }],
    ['同版の取得日時', r => { r.acquired_at = '2024-03-02T08:03:12.000000Z'; }],
    ['同版の利用開始日時', r => { r.available_at = '2024-03-02T08:03:12.000003Z'; }],
  ]) {
    const latest = response(2);
    change(latest);
    api.respond(response(2), latest);
    await assert.rejects(api.compare('search_console', 2), { code: 'unavailable' }, name);
  }
});

test('どちらかの読取拒否、通信失敗、切替後の遅着では版比較を返さない', async t => {
  const api = mockApi(t);
  for (const code of ['denied', 'unavailable']) {
    api.reject(code);
    await assert.rejects(api.compare(), { code });
    api.respond(response());
    api.reject(code);
    await assert.rejects(api.compare(), { code });
  }
  api.respond(response());
  api.disconnect();
  await assert.rejects(api.compare(), TypeError);
  const controller = new AbortController();
  api.respond(response());
  const pending = api.compare('search_console', 1, controller.signal);
  controller.abort();
  await assert.rejects(pending, { name: 'AbortError' });
  assert.equal(api.calls.length, 9);
});

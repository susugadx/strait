import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ApiError } from '../src/api.ts';
import { adjacentFileDay, fileRevision, isFileDayInPeriod, readFileReport } from '../src/file-report.ts';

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
  let body;
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (path, request) => {
    calls.push([path, request]);
    return Response.json(body);
  });
  return {
    calls,
    respond: result => { body = { status: 'ok', result }; },
    reject: code => { body = { status: 'error', code }; },
    read: (medium = 'search_console', revision) => readFileReport(token, scope, medium, revision, new AbortController().signal),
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

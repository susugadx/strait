import assert from 'node:assert/strict';
import { test } from 'node:test';
import { compareFileReport } from '../src/file-comparison.ts';
import { filePeriodCsv, selectFilePeriodRows } from '../src/file-period-rows.ts';

const scope = {
  business_id: '00000000-0000-4000-8000-000000000101',
  purpose: 'acquisition',
  work_id: '00000000-0000-4000-8000-000000000102',
};
const sourceId = '00000000-0000-4000-8000-000000000103';
const acquiredAt = '2024-03-04T08:03:12.000001Z';
const availableAt = '2024-03-04T08:03:12.000002Z';
const dates = ['2024-02-28', '2024-02-29', '2024-03-01', '2024-03-02', '2024-03-03'];
const periods = {
  before: { start: dates[0], end: dates[1] },
  after: { start: dates[3], end: dates[4] },
};
const confirmed = value => ({ value: String(value), finality: 'final' });
const provisional = value => ({ value: String(value), finality: 'provisional' });
const missing = { value: null, finality: null };
const indexed = (day, clicks, impressions) => ({ day, total: confirmed(clicks), impressions: confirmed(impressions), details: [] });
const detailed = (day, total, details = []) => ({ day, total, impressions: null, details });
const detail = (label, cell) => ({ label, cell });

function report(days, { medium = 'search_console', revision = 2, propertyId = '架空の集客サイト' } = {}) {
  return {
    report: { format: 1, source_id: sourceId, revision, medium, property_id: propertyId, region: 'JP',
      period_start: dates[0], period_end: dates[4], days },
    acquired_at: acquiredAt,
    available_at: availableAt,
  };
}

test('選択日ごとの検索総計、期間合計と期間CTRを同じ比較から出し、選択外の日は出力しない', () => {
  const input = report([
    indexed(dates[0], 1, 2), indexed(dates[1], 9, 98), indexed(dates[2], 9999, 10000),
    indexed(dates[3], 0, 0), indexed(dates[4], 8, 40),
  ]);
  const selected = selectFilePeriodRows(input, periods, scope);
  assert.ok(selected);
  assert.deepEqual(selected.comparison, compareFileReport(input, periods));
  assert.deepEqual(selected.periods, periods);
  assert.deepEqual(selected.scope, scope);
  assert.equal(selected.sourceRevision, 2);
  assert.equal(selected.acquiredAt, acquiredAt);
  assert.equal(selected.availableAt, availableAt);
  assert.equal(selected.totalCount, 14);
  assert.equal(selected.detailCount, 0);

  const totals = selected.rows.filter(row => row.kind === 'period-total');
  assert.deepEqual(totals.map(({ phase, metric, day, state, value, numerator, denominator }) =>
    [phase, metric, day, state, value, numerator, denominator]), [
    ['before', 'clicks', null, 'confirmed', '10', null, null],
    ['before', 'impressions', null, 'confirmed', '100', null, null],
    ['before', 'ctr', null, 'confirmed', null, '10', '100'],
    ['after', 'clicks', null, 'confirmed', '8', null, null],
    ['after', 'impressions', null, 'confirmed', '40', null, null],
    ['after', 'ctr', null, 'confirmed', null, '8', '40'],
  ]);
  const days = selected.rows.filter(row => row.kind === 'day-total');
  assert.deepEqual(days.map(({ day, metric, value }) => [day, metric, value]), [
    [dates[0], 'clicks', '1'], [dates[0], 'impressions', '2'],
    [dates[1], 'clicks', '9'], [dates[1], 'impressions', '98'],
    [dates[3], 'clicks', '0'], [dates[3], 'impressions', '0'],
    [dates[4], 'clicks', '8'], [dates[4], 'impressions', '40'],
  ]);
  const csv = filePeriodCsv(selected);
  const lines = csv.trimEnd().split('\r\n');
  assert.equal(lines.length, 15);
  for (const line of lines.slice(1)) {
    assert.ok(line.startsWith(`${scope.business_id},acquisition,${scope.work_id},search_console,${sourceId},2,架空の集客サイト,JP,${acquiredAt},${availableAt},`));
    assert.equal(line.split(',').length, lines[0].split(',').length);
  }
  assert.ok(csv.includes('前期,2024-02-28,2024-02-29,,期間総計,クリック率,,confirmed,,,10,100\r\n'));
  assert.ok(csv.includes('後期,2024-03-02,2024-03-03,2024-03-02,日別総計,検索の表示回数,,confirmed,,0,,\r\n'));
  assert.doesNotMatch(csv, /2024-03-01|9999|ページ閲覧数/);
  assert.ok(csv.endsWith('\r\n'));
});

test('GA4の全日と明細で日付行なし・総計行なし・欠測・確定0を区別し、版を混ぜない', () => {
  const first = report([
    detailed(dates[0], null, [detail('/架空ページ', confirmed(12)), detail('/欠測', missing)]),
    detailed(dates[2], confirmed(1), [detail('/選択外', confirmed(1))]),
    detailed(dates[3], missing), detailed(dates[4], confirmed(0)),
  ], { medium: 'ga4' });
  const corrected = report([
    detailed(dates[0], confirmed(2)), detailed(dates[1], confirmed(3)),
    detailed(dates[3], confirmed(4)), detailed(dates[4], confirmed(5)),
  ], { medium: 'ga4', revision: 3 });
  const selected = selectFilePeriodRows(first, periods, scope);
  const revised = selectFilePeriodRows(corrected, periods, scope);
  assert.equal(selected.totalCount, 8);
  assert.equal(selected.detailCount, 2);
  assert.equal(revised.totalCount, 6);
  assert.equal(revised.detailCount, 0);
  assert.deepEqual(selected.rows.map(({ kind, metric, day, label, state, value, reasons }) =>
    [kind, metric, day, label, state, value, reasons]), [
    ['period-total', 'views', null, null, 'pending', null, ['no-metric', 'no-day']],
    ['day-total', 'views', dates[0], null, 'no-metric', null, []],
    ['detail', 'views', dates[0], '/架空ページ', 'confirmed', '12', []],
    ['detail', 'views', dates[0], '/欠測', 'missing', null, []],
    ['day-total', 'views', dates[1], null, 'no-day', null, []],
    ['period-total', 'views', null, null, 'pending', null, ['missing']],
    ['day-total', 'views', dates[3], null, 'missing', null, []],
    ['day-total', 'views', dates[4], null, 'confirmed', '0', []],
  ]);
  assert.deepEqual(revised.rows.filter(row => row.kind === 'period-total').map(row => row.value), ['5', '9']);
  assert.match(filePeriodCsv(selected), /期間総計,ページ閲覧数,,pending,no-metric\|no-day,,,\r\n/);
  assert.doesNotMatch(filePeriodCsv(selected), /選択外|検索の表示回数|クリック率/);
  assert.doesNotMatch(filePeriodCsv(revised), /架空ページ|欠測/);
  assert.equal(selected.sourceRevision, 2);
  assert.equal(revised.sourceRevision, 3);
});

test('暫定の0件を日別総計と明細に保持し、期間総計やCTRの確定値には用いない', () => {
  const input = report([
    detailed(dates[0], provisional(0), [detail('架空検索語', provisional(0))]),
    detailed(dates[1], provisional(2)), detailed(dates[3], provisional(3)), detailed(dates[4], provisional(4)),
  ]);
  const selected = selectFilePeriodRows(input, periods, scope);
  const before = selected.rows.filter(row => row.phase === 'before');
  assert.deepEqual(before.map(({ kind, metric, state, value, reasons }) => [kind, metric, state, value, reasons]), [
    ['period-total', 'clicks', 'pending', null, ['provisional']],
    ['period-total', 'impressions', 'pending', null, ['no-metric']],
    ['period-total', 'ctr', 'pending', null, ['incomplete']],
    ['day-total', 'clicks', 'provisional', '0', []],
    ['day-total', 'impressions', 'no-metric', null, []],
    ['detail', 'clicks', 'provisional', '0', []],
    ['day-total', 'clicks', 'provisional', '2', []],
    ['day-total', 'impressions', 'no-metric', null, []],
  ]);
  assert.match(filePeriodCsv(selected), /明細,クリック数,架空検索語,provisional,,0,,\r\n/);
});

test('件数と分数を十進文字列で出し、単日の64ビット上限とそれを超える期間合計を保つ', () => {
  const max = 9_223_372_036_854_775_807n;
  const input = report([
    indexed(dates[0], max, max), indexed(dates[1], max, max),
    indexed(dates[3], max - 1n, max), indexed(dates[4], max, max),
  ]);
  const selected = selectFilePeriodRows(input, periods, scope);
  const csv = filePeriodCsv(selected);
  assert.match(csv, /期間総計,クリック数,,confirmed,,18446744073709551614,,\r\n/);
  assert.match(csv, /期間総計,クリック率,,confirmed,,,18446744073709551613,18446744073709551614\r\n/);
  assert.match(csv, /日別総計,クリック数,,confirmed,,9223372036854775806,,\r\n/);
});

test('無効な期間と自社集客以外の目的に出力用データを返さない', () => {
  const input = report([indexed(dates[0], 1, 2)]);
  assert.ok(selectFilePeriodRows(input, periods, scope));
  for (const invalid of [
    { ...periods, before: { start: '', end: dates[1] } },
    { ...periods, before: { start: dates[1], end: dates[0] } },
    { ...periods, after: { start: dates[1], end: dates[2] } },
    { ...periods, after: { start: dates[3], end: dates[3] } },
  ]) {
    assert.equal(selectFilePeriodRows(input, invalid, scope), undefined);
  }
  assert.equal(selectFilePeriodRows(input, periods, { ...scope, purpose: 'sales' }), undefined);
});

test('選択範囲の全明細を検査し、一つでも式の候補ならCSV全体を保留する', () => {
  for (const label of ['=1', '＋1', '−1', '＠架空', '\u200B\uFEFF　＝１']) {
    const details = Array.from({ length: 61 }, (_, i) => detail(`架空${i}`, confirmed(1)));
    details.push(detail(label, confirmed(1)));
    const input = report([detailed(dates[4], confirmed(62), details)]);
    const selected = selectFilePeriodRows(input, periods, scope);
    assert.equal(selected.rows.at(-1).label, label);
    assert.equal(selected.detailCount, 62);
    assert.equal(filePeriodCsv(selected), undefined);

    const earlier = selectFilePeriodRows(input, { ...periods, after: { start: dates[2], end: dates[3] } }, scope);
    assert.equal(earlier.detailCount, 0);
    assert.ok(filePeriodCsv(earlier));
  }
  const suspiciousProperty = report([detailed(dates[0], confirmed(1))], { propertyId: '@架空の対象' });
  assert.equal(filePeriodCsv(selectFilePeriodRows(suspiciousProperty, periods, scope)), undefined);
});

test('対象と明細のカンマと引用符はデータを加工せずCSVの引用で保持する', () => {
  const input = report([
    detailed(dates[0], confirmed(1), [detail('架空,"検索語"', confirmed(1))]),
  ], { propertyId: '架空,"対象"' });
  const selected = selectFilePeriodRows(input, periods, scope);
  assert.equal(selected.propertyId, '架空,"対象"');
  assert.equal(selected.rows.find(row => row.kind === 'detail').label, '架空,"検索語"');
  const csv = filePeriodCsv(selected);
  assert.ok(csv.includes(',"架空,""対象""",JP,'));
  assert.ok(csv.includes('明細,クリック数,"架空,""検索語""",confirmed,,1,,\r\n'));
  assert.notEqual(csv.codePointAt(0), 0xfeff);
});

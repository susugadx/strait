import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileReport } from '../src/file-report.ts';
import { compareFileDetails, orderedDetails, compareFileReport, formatComparisonPercent, initialComparisonPeriods } from '../src/file-comparison.ts';

const source = '00000000-0000-4000-8000-000000000003';
const scope = {
  business_id: '00000000-0000-4000-8000-000000000001',
  purpose: 'acquisition',
  work_id: '00000000-0000-4000-8000-000000000002',
};
const dates = ['2024-02-28', '2024-02-29', '2024-03-01', '2024-03-02', '2024-03-03'];
const measured = (value, finality = 'final') => ({ value: String(value), finality });
const missing = { value: null, finality: null };
const row = (day, total, impressions = null, details = []) => ({ day, total, impressions, details });
const searchDay = (day, clicks, impressions) => row(day, measured(clicks), measured(impressions));
const certain = value => ({ kind: 'confirmed', value });
const waiting = (...reasons) => ({ kind: 'pending', reasons });
const rateWaiting = reason => ({ kind: 'pending', reason });
const fraction = (numerator, denominator) => ({ numerator, denominator });
const windows = (start, end, later, last) => ({ before: { start, end }, after: { start: later, end: last } });
const periods = windows(dates[0], dates[1], dates[3], dates[4]);
const weightedDays = [
  searchDay(dates[0], 1, 2), searchDay(dates[1], 9, 98), searchDay(dates[2], 99, 100),
  searchDay(dates[3], 0, 0), searchDay(dates[4], 8, 40),
];

function result(days, { medium = 'search_console', revision = 1, end = dates[4] } = {}) {
  return {
    report: { format: 1, source_id: source, revision, medium, property_id: '架空の集客サイト', region: 'JP',
      period_start: dates[0], period_end: end, days },
    acquired_at: '2024-03-04T08:03:12.000001Z',
    available_at: '2024-03-04T08:03:12.000002Z',
  };
}

function metricOf(comparison, name) {
  assert.equal(comparison.kind, 'ready');
  const metric = comparison.metrics.find(item => item.metric === name);
  assert.ok(metric, name);
  return metric;
}

test('照会で得た1版の前期・後期を比べ、間の日を外して期間合計でCTRを計算する', async t => {
  const stored = result(weightedDays, { revision: 2 });
  t.mock.method(globalThis, 'fetch', async () =>
    Response.json({ status: 'ok', result: { operation: 'read_file_report', scope, ...stored } }));
  const loaded = await readFileReport('00'.repeat(32), scope, 'search_console', 2, new AbortController().signal);
  const comparison = compareFileReport(loaded, periods);

  assert.deepEqual(comparison.beforeDays, dates.slice(0, 2));
  assert.deepEqual(comparison.afterDays, dates.slice(3));
  assert.deepEqual(metricOf(comparison, 'clicks'), {
    metric: 'clicks', before: certain(10n), after: certain(8n), delta: -2n, relative: fraction(-2n, 10n),
  });
  assert.deepEqual(metricOf(comparison, 'impressions'), {
    metric: 'impressions', before: certain(100n), after: certain(40n), delta: -60n, relative: null,
  });
  const ctr = metricOf(comparison, 'ctr');
  assert.deepEqual(ctr, {
    metric: 'ctr', before: certain(fraction(10n, 100n)), after: certain(fraction(8n, 40n)),
    delta: fraction(400n, 4000n),
  });
  assert.equal(formatComparisonPercent(ctr.before.value), '10');
  assert.equal(formatComparisonPercent(ctr.after.value), '20');
  assert.equal(formatComparisonPercent(ctr.delta, true), '+10');
});

test('Search Consoleの検索語明細は加算せず、表示回数の列がなくてもクリック数は比較できる', () => {
  const rows = [
    row(dates[0], measured(5), null, [{ label: '架空語', cell: measured(5) }]),
    row(dates[1], measured(0)),
    row(dates[3], measured(3), null, [{ label: '別の架空語', cell: measured(1) }]),
    row(dates[4], measured(2)),
  ];
  const compared = compareFileReport(result(rows), periods);
  assert.deepEqual(metricOf(compared, 'clicks'), {
    metric: 'clicks', before: certain(5n), after: certain(5n), delta: 0n, relative: fraction(0n, 5n),
  });
  const impressions = metricOf(compared, 'impressions');
  assert.deepEqual(impressions.before, waiting('no-metric'));
  assert.deepEqual(impressions.after, waiting('no-metric'));
  assert.equal(impressions.delta, null);
  assert.equal(metricOf(compared, 'ctr').delta, null);
});

test('検索の片方の指標が欠測でも、別の指標の確定実測は計算する', () => {
  const absentImpression = [...weightedDays];
  absentImpression[0] = row(dates[0], measured(1), missing);
  const first = compareFileReport(result(absentImpression), periods);
  assert.equal(metricOf(first, 'clicks').delta, -2n);
  assert.deepEqual(metricOf(first, 'impressions').before, waiting('missing'));
  assert.deepEqual(metricOf(first, 'ctr').before, rateWaiting('incomplete'));
  assert.deepEqual(metricOf(first, 'ctr').after, certain(fraction(8n, 40n)));

  const absentClick = [...weightedDays];
  absentClick[4] = row(dates[4], missing, measured(40));
  const second = compareFileReport(result(absentClick), periods);
  assert.equal(metricOf(second, 'impressions').delta, -60n);
  assert.deepEqual(metricOf(second, 'clicks').after, waiting('missing'));
  assert.equal(metricOf(second, 'ctr').delta, null);
});

test('GA4はページ別を足さず、総計行なし・日付行なし・欠測・暫定・確定0を区別する', () => {
  const rows = [
    row(dates[0], null, null, [{ label: '/fictional', cell: measured(12) }]),
    row(dates[3], missing),
    row(dates[4], measured(0)),
  ];
  const compared = compareFileReport(result(rows, { medium: 'ga4' }), periods);
  assert.deepEqual(compared.metrics.map(item => item.metric), ['views']);
  assert.deepEqual(metricOf(compared, 'views'), {
    metric: 'views', before: waiting('no-metric', 'no-day'), after: waiting('missing'), delta: null, relative: null,
  });

  const singleDays = windows(dates[3], dates[3], dates[4], dates[4]);
  const provisional = [row(dates[3], missing), row(dates[4], measured(0, 'provisional'))];
  const pending = compareFileReport(result(provisional, { medium: 'ga4' }), singleDays);
  assert.deepEqual(metricOf(pending, 'views').after, waiting('provisional'));

  const zeroThenFour = [row(dates[3], measured(0)), row(dates[4], measured(4))];
  const complete = compareFileReport(result(zeroThenFour, { medium: 'ga4' }), singleDays);
  assert.deepEqual(metricOf(complete, 'views'), {
    metric: 'views', before: certain(0n), after: certain(4n), delta: 4n, relative: null,
  });
});

test('クリック0の率は確定し、クリックのある表示0の日と期間全体の表示0は保留する', () => {
  const rows = [
    searchDay(dates[0], 0, 2), searchDay(dates[1], 0, 2),
    searchDay(dates[3], 1, 0), searchDay(dates[4], 2, 4),
  ];
  const inconsistent = compareFileReport(result(rows), periods);
  assert.deepEqual(metricOf(inconsistent, 'clicks'), {
    metric: 'clicks', before: certain(0n), after: certain(3n), delta: 3n, relative: null,
  });
  assert.equal(metricOf(inconsistent, 'impressions').delta, 0n);
  assert.deepEqual(metricOf(inconsistent, 'ctr').before, certain(fraction(0n, 4n)));
  assert.deepEqual(metricOf(inconsistent, 'ctr').after, rateWaiting('clicks-without-impressions'));
  assert.equal(metricOf(inconsistent, 'ctr').delta, null);

  const withoutImpressions = [...rows.slice(0, 2), searchDay(dates[3], 0, 0), searchDay(dates[4], 0, 0)];
  const zeros = compareFileReport(result(withoutImpressions), periods);
  assert.equal(metricOf(zeros, 'impressions').delta, -4n);
  assert.deepEqual(metricOf(zeros, 'ctr').after, rateWaiting('zero-impressions'));
});

test('期間合計がi64を超えても1件差と分数を精度どおり保持する', () => {
  const max = 9_223_372_036_854_775_807n;
  const rows = [
    searchDay(dates[0], max, max), searchDay(dates[1], max, max),
    searchDay(dates[3], max - 1n, max), searchDay(dates[4], max, max),
  ];
  const compared = compareFileReport(result(rows), periods);
  const clicks = metricOf(compared, 'clicks');
  const all = 18_446_744_073_709_551_614n;
  assert.deepEqual(clicks.before, certain(all));
  assert.deepEqual(clicks.after, certain(all - 1n));
  assert.equal(clicks.delta, -1n);
  assert.deepEqual(clicks.relative, fraction(-1n, all));
  assert.deepEqual(metricOf(compared, 'ctr').delta, fraction(-all, all * all));
  assert.equal(formatComparisonPercent(fraction(all, 1n)), '1,844,674,407,370,955,161,400');
  assert.equal(formatComparisonPercent(fraction(1n, 800n)), '0.13');
  assert.equal(formatComparisonPercent(fraction(-1n, 800n)), '−0.13');
  assert.equal(formatComparisonPercent(clicks.relative, true), '0');
});

test('閏日を含む観測期間はUTCで両端を含め、無効な入力には比較結果を返さない', () => {
  const selected = windows(dates[0], dates[1], dates[2], dates[3]);
  const loaded = result(weightedDays);
  assert.deepEqual(initialComparisonPeriods(loaded), windows(dates[0], dates[0], dates[1], dates[1]));
  const valid = compareFileReport(loaded, selected);
  assert.deepEqual(valid.beforeDays, dates.slice(0, 2));
  assert.deepEqual(valid.afterDays, dates.slice(2, 4));

  const invalid = [
    ['invalid-day', windows('', dates[1], dates[2], dates[3])],
    ['invalid-day', windows('2024-02-27', dates[1], dates[2], dates[3])],
    ['invalid-day', windows(dates[0], dates[1], dates[2], '2024-03-04')],
    ['invalid-day', windows(dates[0], '2024-02-30', dates[2], dates[3])],
    ['reversed', windows(dates[1], dates[0], dates[2], dates[3])],
    ['overlap', windows(dates[0], dates[1], dates[1], dates[2])],
    ['overlap', windows(dates[2], dates[3], dates[0], dates[1])],
    ['different-length', windows(dates[0], dates[0], dates[2], dates[3])],
  ];
  for (const [issue, selection] of invalid) {
    assert.deepEqual(compareFileReport(loaded, selection), { kind: 'invalid', issue });
  }

  const oneDay = result([weightedDays[0]], { end: dates[0] });
  assert.equal(initialComparisonPeriods(oneDay), null);
  assert.deepEqual(compareFileReport(oneDay, selected), { kind: 'invalid', issue: 'too-short' });
});

test('同一の明細名を日付と版で照合し、選択外の日付と訂正前の値を補わない', () => {
  const first = '店舗 a';
  const second = '店舗  a';
  const both = (date, value, other) => row(date, null, null,
    [{ label: first, cell: measured(value) }, { label: second, cell: measured(other) }]);
  const input = result([
    both(dates[0], 4, 0), both(dates[1], 7, 0),
    row(dates[2], null, null, [{ label: '対象外', cell: measured(999) }]),
    both(dates[3], 0, 1), both(dates[4], 0, 4),
  ]);
  const comparison = compareFileReport(input, periods);
  const changes = compareFileDetails(input, comparison);
  assert.equal(changes.length, 2);
  assert.deepEqual(changes.map(({ label, delta }) => [label, delta]), [[first, -11n], [second, 5n]]);
  assert.deepEqual(metricOf(comparison, 'clicks').before, waiting('no-metric'));
  assert.throws(() => changes[0].cellAt(dates[2]), RangeError);
  assert.deepEqual(changes[0].cellAt(dates[3]), measured(0));
  assert.deepEqual(orderedDetails(changes, '店舗 ', 'growth').map(row => row.label), [second, first]);
  assert.deepEqual(orderedDetails(changes, '店舗  ', 'name').map(row => row.label), [second]);
  assert.equal(changes[0].label, first);

  const corrected = result(input.report.days.slice(1), { revision: 2 });
  const revised = compareFileDetails(corrected, compareFileReport(corrected, periods))[0];
  assert.deepEqual(revised.before, waiting('no-day'));
  assert.equal(revised.cellAt(dates[0]), 'no-day');
  assert.equal(revised.delta, null);
  assert.deepEqual(changes[0].before, certain(11n));
});

test('明細がない日、欠測、暫定、日付行なしを区別し確定した総計0で補わない', () => {
  const label = '__proto__';
  const input = result([
    row(dates[0], null, null, [{ label, cell: missing }]),
    row(dates[1], measured(0, 'provisional')),
    row(dates[3], null, null, [{ label, cell: measured(0, 'provisional') }]),
  ], { medium: 'ga4' });
  const [change] = compareFileDetails(input, compareFileReport(input, periods));
  assert.deepEqual(change.before, waiting('no-detail', 'missing'));
  assert.deepEqual(change.after, waiting('no-day', 'provisional'));
  assert.equal(change.delta, null);
  assert.deepEqual(change.cellAt(dates[0]), missing);
  assert.equal(change.cellAt(dates[1]), 'no-detail');
  assert.deepEqual(change.cellAt(dates[3]), measured(0, 'provisional'));
  assert.equal(change.cellAt(dates[4]), 'no-day');

  const confirmed = result([row(dates[0], null, null, [{ label, cell: measured(0) }]), row(dates[1], measured(0))]);
  const [only] = compareFileDetails(confirmed, compareFileReport(confirmed, initialComparisonPeriods(confirmed)));
  assert.deepEqual(only.before, certain(0n));
  assert.deepEqual(only.after, waiting('no-detail'));
  assert.equal(only.delta, null);
});

test('1万明細の末尾も検索し、安全な整数の範囲を超える増減の順序と未確定の位置を保つ', () => {
  const limit = 4503599627371499n;
  const days = [0, 1, 3, 4].map((index, offset) => row(dates[index], null, null,
    Array.from({ length: 2500 }, (_, number) => ({
      label: '/page-' + number,
      cell: number === 0 ? missing : measured(offset < 2 && number < 3 ? limit - BigInt(number) : 0),
    }))));
  const input = result(days, { medium: 'ga4' });
  const changes = compareFileDetails(input, compareFileReport(input, periods));
  assert.equal(changes.length, 2500);
  const sorted = orderedDetails(changes, '', 'decline');
  assert.equal(sorted[0].delta, -2n * (limit - 1n));
  assert.equal(sorted[1].label, '/page-2');
  assert.equal(sorted.at(-1).delta, null);
  assert.equal(orderedDetails(changes, '', 'growth').at(-1).delta, null);
  assert.deepEqual(orderedDetails(changes, '-2499', 'name').map(row => row.label), ['/page-2499']);
});

test('訂正版で消えた日を以前の版から補わない', () => {
  const first = result(weightedDays);
  const correction = result(weightedDays.slice(1), { revision: 2 });
  assert.equal(metricOf(compareFileReport(first, periods), 'clicks').delta, -2n);
  const afterCorrection = metricOf(compareFileReport(correction, periods), 'clicks');
  assert.deepEqual(afterCorrection.before, waiting('no-day'));
  assert.deepEqual(afterCorrection.after, certain(8n));
  assert.equal(afterCorrection.delta, null);
  assert.equal(metricOf(compareFileReport(first, periods), 'clicks').delta, -2n);
});

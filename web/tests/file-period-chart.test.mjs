import { test } from 'node:test';
import assert from 'node:assert/strict';
import { drawFilePeriods } from '../src/file-period-chart.ts';
import { presentFileMetric } from '../src/file-comparison-display.ts';

const period = day => ({ start: day, end: day });
const count = value => ({ kind: 'confirmed', value });
const ratio = (numerator, denominator) => count({ numerator, denominator });
const clicks = { metric: 'clicks', before: count(10n), after: count(8n), delta: -2n,
  relative: { numerator: -2n, denominator: 10n } };
const ctr = { metric: 'ctr', before: ratio(10n, 100n), after: ratio(8n, 40n),
  delta: { numerator: 400n, denominator: 4000n } };
const pending = { metric: 'impressions', before: count(100n),
  after: { kind: 'pending', reasons: ['no-day', 'missing'] }, delta: null };
const selection = {
  comparison: { metrics: [clicks, ctr] }, medium: 'search_console', sourceId: 'source',
  sourceRevision: 7, acquiredAt: '2020-11-16T17:00:00Z',
  periods: { before: period('2020-11-10'), after: period('2020-11-12') },
};

test('期間の率の差・前期比・保留を区別する', () => {
  assert.deepEqual(presentFileMetric(ctr), { label: 'クリック率（CTR）', before: '10%', after: '20%',
    widths: [50, 100], change: '+10 ポイント', relative: null });
  assert.deepEqual(presentFileMetric(clicks), { label: 'クリック数', before: '10 件', after: '8 件',
    widths: [100, 80], change: '−2 件', relative: '−20%' });
  assert.deepEqual(presentFileMetric(pending), { label: '検索の表示回数', before: '100 件',
    after: '保留（日付の行なし・欠測）', widths: null, change: '保留', relative: null });
});

function drawing(width) {
  const words = [], bars = [];
  return { words, bars, getContext: () => ({
    scale() {},
    measureText() { return { width, actualBoundingBoxLeft: 0, actualBoundingBoxRight: width }; },
    fillText(text) { words.push(text); },
    fillRect(x, y, length, h) { if (h === 7) bars.push(Math.round(length)); },
  }) };
}

test('最小の正の棒と実測0を画像でも区別する', () => {
  const metrics = [
    { metric: 'impressions', before: count(1n), after: count(2001n), delta: 2000n, relative: null },
    { metric: 'clicks', before: count(0n), after: count(2001n), delta: 2001n, relative: null },
  ];
  const canvas = drawing(50);
  assert.ok(drawFilePeriods(canvas, { ...selection, comparison: { metrics } }));
  assert.deepEqual(canvas.bars, [490, 1, 490, 490, 490, 0, 490, 490]);
});

test('画像で照会版と両期間を明記し、指標ごとに長さを比べる', () => {
  const canvas = drawing(50);
  assert.ok(drawFilePeriods(canvas, selection));
  assert.deepEqual([canvas.width, canvas.height], [2000, 1300]);
  assert.deepEqual(canvas.bars, [490, 490, 490, 392, 490, 245, 490, 490]);
  for (const word of ['source', '第7版', '2020-11-10', '2020-11-12', '−20%', '+10 ポイント']) {
    assert.ok(canvas.words.some(value => value.includes(word)));
  }
  assert.equal(drawFilePeriods(drawing(1500), selection), false);
  assert.equal(drawFilePeriods({ getContext: () => null }, selection), false);
});

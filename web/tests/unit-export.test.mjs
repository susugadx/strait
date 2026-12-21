import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { parseSheet } from '../src/read-sheet.ts';
import { resolveSheet, sourceRefs } from '../src/sheet.ts';
import { unitCsv } from '../src/unit-export.ts';

const scope = {
  business_id: '00000000-0000-4000-8000-000000000401',
  purpose: 'client_operations',
  work_id: '00000000-0000-4000-8000-000000000402',
};
const first = { artifact_id: '00000000-0000-4000-8000-000000000403', revision: 1 };
const costId = '00000000-0000-4000-8000-000000000304';
const receptionsId = '00000000-0000-4000-8000-000000000305';
const acquired = '2026-12-16T09:00:00+09:00';
const published = '2026-12-15T09:00:00+09:00';
const terms = '架空資料の比較用';
const missing = { state: 'not_acquired' };
const measured = (value, finality = 'final') => ({ state: 'measured', value, finality });
const calculated = (quotient_yen, remainder_yen = '0', finality = 'final') =>
  ({ state: 'calculated', quotient_yen, remainder_yen, finality });

function fixture(name) {
  const path = '../../crates/strait-contract/tests/fixtures/report/' + name + '.json';
  return JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));
}

function report({ afterRevision = 2, costRevision = 1, receptionsRevision = 2,
  cost = measured('12000'), receptions = measured('8'), result = calculated('1500') } = {}) {
  const draft = fixture('draft');
  const before = fixture('before');
  const after = fixture('after');
  after.receptions = receptions.state === 'measured' ? { state: 'measured', value: receptions.value } : missing;
  after.unit_cost_sources = {
    cost: { source_id: costId, revision: costRevision },
    receptions: { source_id: receptionsId, revision: receptionsRevision },
  };
  const evidence = (source, locator, period, published_at = null) =>
    ({ source, locator, acquired_at: acquired, published_at, usage_terms: terms, period });
  const detail = (source, locator, unit, observation, publishedAt) => ({
    evidence: evidence(source, locator, after.period, publishedAt),
    content: { subject_id: after.subject_id, reception_definition: after.reception_definition, unit, observation },
  });
  const comparison = receptions.state === 'not_acquired'
    ? { events: 'decreased', receptions: 'unknown', assessment: 'pending' }
    : receptions.value === '8'
      ? { events: 'decreased', receptions: 'unchanged', assessment: 'check_measurement' }
      : { events: 'decreased', receptions: 'decreased', assessment: 'both_decreased_cause_unknown' };
  return {
    objective: '架空の報告作業', drafts: [], comparison,
    sources: [
      { evidence: evidence(draft.before, '前期の受付集計', before.period), content: before },
      { evidence: evidence({ ...draft.after, revision: afterRevision }, '後期の受付集計', after.period), content: after },
    ],
    unit_cost: {
      cost: detail(after.unit_cost_sources.cost, '架空の費用明細', '円', cost, published),
      receptions: detail(after.unit_cost_sources.receptions, '架空の実受付明細', '件', receptions),
      result,
    },
  };
}

function savedReport(snapshot, version = first) {
  const cited_sources = snapshot.sources.map(item => item.evidence);
  return {
    ...version, ...('unit_cost' in snapshot ? { unit_cost: snapshot.unit_cost } : {}),
    draft: { ...fixture('draft'), before: cited_sources[0].source, after: cited_sources[1].source },
    cited_sources, cited_content: snapshot.sources.map(item => item.content), comparison: snapshot.comparison,
  };
}

function parsed(snapshot, expectedScope = scope) {
  const work = parseSheet(expectedScope, snapshot);
  assert.ok(work);
  return work;
}

const header = [
  '事業ID,目的,仕事ID,根拠,報告ID,報告版,前期出典ID,前期出典版,後期出典ID,後期出典版',
  '対象ID,開始日時（以上）,終了日時（未満）,UTCオフセット',
  '費用出典ID,費用出典版,費用所在,費用取得日時,費用公開日時,費用利用条件,費用明細の受付定義,費用単位,費用状態,費用値,費用確度',
  '受付出典ID,受付出典版,受付所在,受付取得日時,受付公開日時,受付利用条件,受付明細の受付定義,受付単位,受付状態,受付値,受付確度',
  '結果状態,整数商（円）,余り（円）,結果確度',
].join(',');

test('保存時と最新の根拠を出力し、訂正と再照会の後も保存版が同じバイト列になる', () => {
  const original = report();
  original.drafts = [savedReport(original)];
  const corrected = report({ afterRevision: 4, costRevision: 2, receptionsRevision: 3,
    cost: measured('12501'), receptions: measured('5'), result: calculated('2500', '1') });
  corrected.drafts = [savedReport(corrected, { ...first, revision: 2 }), ...original.drafts];
  const saved = unitCsv(parsed(original), first);
  const latest = unitCsv(parsed(corrected));
  const reloaded = parsed(JSON.parse(JSON.stringify(corrected)));
  assert.deepEqual(Buffer.from(unitCsv(reloaded, first), 'utf8'), Buffer.from(saved, 'utf8'));
  assert.equal(unitCsv(reloaded), latest);

  const { subject_id, reception_definition, period } = fixture('after');
  const { before, after } = fixture('draft');
  const expected = (identity, afterRevision, cost, reception, result) => [
    scope.business_id, 'client_operations', scope.work_id, ...identity,
    before.source_id, '1', after.source_id, afterRevision, subject_id, period.start_at, period.end_at, 'UTC+09:00',
    costId, cost[0], '架空の費用明細', acquired, published, terms, reception_definition, '円', 'measured', cost[1], 'final',
    receptionsId, reception[0], '架空の実受付明細', acquired, '', terms, reception_definition, '件', 'measured', reception[1], 'final',
    'calculated', result[0], result[1], 'final',
  ].join(',');
  assert.equal(saved, `${header}\r\n${expected(['保存時', first.artifact_id, '1'], '2', ['1', '12000'], ['2', '8'], ['1500', '0'])}\r\n`);
  assert.equal(latest, `${header}\r\n${expected(['最新', '', ''], '4', ['2', '12501'], ['3', '5'], ['2500', '1'])}\r\n`);
  assert.doesNotMatch(saved + latest, /架空の報告作業|フォーム|原因|記録方法|前期の受付集計|後期の受付集計/);
});

test('消えた報告ID・版、単価を持たない旧版、自社集客からは出力を作らない', () => {
  const legacy = report({ afterRevision: 1 });
  delete legacy.unit_cost;
  delete legacy.sources[1].content.unit_cost_sources;
  assert.equal(unitCsv(parsed(legacy)), undefined);

  const current = report();
  const legacyVersion = { ...first, revision: 2 };
  const work = parsed({ ...current, drafts: [savedReport(current), savedReport(legacy, legacyVersion)] });
  assert.ok(unitCsv(work, first));
  assert.ok(unitCsv(work));
  for (const unavailable of [legacyVersion, { ...first, revision: 3 }, { ...first, artifact_id: scope.work_id }]) {
    assert.equal(unitCsv(work, unavailable), undefined);
    const selection = resolveSheet(work, unavailable, { refs: sourceRefs(work.latest), text: {} });
    if (unavailable !== legacyVersion) {
      assert.equal(selection.available, false);
      assert.equal(selection.references, undefined);
    }
  }

  const acquisition = { objective: current.objective, drafts: [], comparison: null,
    sources: [{ evidence: current.sources[0].evidence, content: '架空の相談メモ' }] };
  assert.equal(unitCsv(parsed(acquisition, { ...scope, purpose: 'acquisition' })), undefined);
});

test('未取得、実測ゼロ、受付ゼロの結果を分け、暫定と大きい十進文字列を維持する', () => {
  const max = '18446744073709551615';
  for (const [cost, receptions, result, costCells, receptionCells, resultCells] of [
    [missing, measured('0'), missing, ['not_acquired', '', ''], ['measured', '0', 'final'], ['not_acquired', '', '', '']],
    [measured('12'), missing, missing, ['measured', '12', 'final'], ['not_acquired', '', ''], ['not_acquired', '', '', '']],
    [measured('12'), measured('0'), { state: 'zero_receptions' },
      ['measured', '12', 'final'], ['measured', '0', 'final'], ['zero_receptions', '', '', '']],
    [measured('0'), measured('8'), calculated('0'),
      ['measured', '0', 'final'], ['measured', '8', 'final'], ['calculated', '0', '0', 'final']],
    [measured(max), measured('2', 'provisional'), calculated('9223372036854775807', '1', 'provisional'),
      ['measured', max, 'final'], ['measured', '2', 'provisional'], ['calculated', '9223372036854775807', '1', 'provisional']],
  ]) {
    const csv = unitCsv(parsed(report({ cost, receptions, result })));
    const cells = csv.split('\r\n')[1].split(',');
    assert.equal(cells.length, 40);
    assert.deepEqual(cells.slice(22, 25), costCells);
    assert.deepEqual(cells.slice(33, 36), receptionCells);
    assert.deepEqual(cells.slice(36), resultCells);
  }
});

test('自由記述のコンマ・引用符・改行を保持し、式候補があればその出力全体を保留する', () => {
  const quoted = report();
  quoted.unit_cost.cost.evidence.locator = '架空の費用,「明細」\r\n"改訂"';
  const file = unitCsv(parsed(quoted));
  assert.ok(file.includes('"架空の費用,「明細」\r\n""改訂"""'));

  for (const candidate of ['＝', '\u200b＋', '\t控え']) {
    const current = report({ afterRevision: 3, costRevision: 2, receptionsRevision: 3 });
    const original = report();
    original.unit_cost.cost.evidence.locator = candidate;
    current.drafts = [savedReport(original)];
    const work = parsed(current);
    assert.equal(unitCsv(work, first), undefined);
    assert.ok(unitCsv(work));
  }
});

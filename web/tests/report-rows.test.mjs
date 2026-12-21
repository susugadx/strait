import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { parseSheet } from '../src/read-sheet.ts';
import { reportCells, reportCsv, selectReportRows } from '../src/report-rows.ts';

const scope = {
  purpose: 'client_operations',
  business_id: '00000000-0000-4000-8000-000000000401',
  work_id: '00000000-0000-4000-8000-000000000402',
};
const first = { artifact_id: '00000000-0000-4000-8000-000000000403', revision: 1 };
const revised = { ...first, revision: 2 };
const both = { events: 'decreased', receptions: 'decreased', assessment: 'both_decreased_cause_unknown' };
const pending = { ...both, receptions: 'unknown', assessment: 'pending' };

function fixture(name) {
  const path = '../../crates/strait-contract/tests/fixtures/report/' + name + '.json';
  return JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));
}

function sources(after = 'after', revision = 1) {
  const { before, after: afterRef } = fixture('draft');
  return [[before, fixture('before')], [afterRef, fixture(after)]].map(([ref, content]) => ({
    content,
    evidence: {
      source: { ...ref, revision },
      locator: '架空の受付集計',
      acquired_at: '2026-12-16T09:00:00+09:00',
      published_at: null,
      period: content.period,
      usage_terms: '架空資料の比較用',
    },
  }));
}

function saved(version, materials, comparison = both) {
  const [before, after] = materials.map(item => item.evidence.source);
  return {
    ...version,
    draft: { ...fixture('draft'), before, after },
    cited_sources: materials.map(item => item.evidence),
    cited_content: materials.map(item => item.content),
    comparison,
  };
}

function snapshot(drafts) {
  return { objective: '架空の報告作業', sources: sources('corrected', 3), comparison: both, drafts };
}

function parsed(result, expectedScope = scope) {
  const work = parseSheet(expectedScope, result);
  assert.ok(work);
  return work;
}

test('選択順にかかわらず前期・後期の正順で、保存版の選択明細だけを返す', () => {
  const work = parsed(snapshot([saved(first, sources())]));
  const result = selectReportRows(work, { scope, version: first, cells: ['after.receptions', 'before.events'] });
  assert.deepEqual(reportCells, ['before.events', 'before.receptions', 'after.events', 'after.receptions']);
  assert.deepEqual(result.scope, scope);
  assert.deepEqual(result.version, first);
  assert.equal(result.selectedCount, 2);
  assert.equal(result.totalCount, 4);
  assert.deepEqual(result.rows.map(row => row.cell), ['before.events', 'after.receptions']);
  assert.deepEqual(result.rows.map(row => row.value), ['20', '4']);
  assert.deepEqual(result.rows[1], {
    cell: 'after.receptions', phase: 'after', metric: 'receptions', state: 'measured', value: '4',
    definition: '受付台帳に登録した問い合わせ件数',
    subjectId: '00000000-0000-4000-8000-000000000301',
    startAt: '2026-12-08T00:00:00+09:00', endBefore: '2026-12-15T00:00:00+09:00', utcOffset: '+09:00',
    sourceId: '00000000-0000-4000-8000-000000000303', sourceRevision: 1, locator: '架空の受付集計',
    acquiredAt: '2026-12-16T09:00:00+09:00', publishedAt: null, usageTerms: '架空資料の比較用', unit: '件',
  });
  const csv = reportCsv(result);
  assert.equal(csv.split('\r\n').length, 4);
  assert.doesNotMatch(csv, /前期,実受付|後期,イベント|ともに減少|原因|記録方法|both_decreased_cause_unknown|架空の報告作業/);
});

test('同じ報告を改訂した後も、指定した版の定義、値、出典版を組み替えずに返す', () => {
  const corrected = sources('corrected', 2);
  for (const item of corrected) item.content.reception_definition = '重複を除いた受付件数';
  const response = snapshot([saved(revised, corrected), saved(first, sources())]);
  for (const item of response.sources) item.content.reception_definition = '未保存の定義';
  response.sources[1].content.receptions.value = '6';
  const work = parsed(response);
  const detail = version => selectReportRows(work, { scope, version, cells: ['after.receptions'] });

  for (const [version, value, definition] of [
    [first, '4', '受付台帳に登録した問い合わせ件数'],
    [revised, '5', '重複を除いた受付件数'],
  ]) {
    const result = detail(version);
    const [row] = result.rows;
    assert.deepEqual(result.version, version);
    assert.equal(row.value, value);
    assert.equal(row.definition, definition);
    assert.equal(row.sourceRevision, version.revision);
    const csv = reportCsv(result);
    assert.ok(csv.includes(definition));
    assert.doesNotMatch(csv, /未保存の定義|送信完了イベント数/);
  }
  assert.equal(detail({ ...first, revision: 3 }), undefined);
});

test('顧客、仕事、目的、報告IDを照合し、最新資料だけの仕事からは出力しない', () => {
  const result = snapshot([saved(first, sources())]);
  const work = parsed(result);
  const selection = { scope, version: first, cells: ['before.events'] };
  assert.ok(selectReportRows(work, selection));
  for (const otherScope of [
    { ...scope, business_id: scope.work_id },
    { ...scope, work_id: scope.business_id },
    { ...scope, purpose: 'acquisition' },
  ]) {
    assert.equal(selectReportRows(work, { ...selection, scope: otherScope }), undefined);
  }
  assert.equal(selectReportRows(work, { ...selection, version: { ...first, artifact_id: scope.work_id } }), undefined);
  assert.equal(selectReportRows(parsed(snapshot([])), selection), undefined);
});

test('選択なし、重複、未知のセルと、保存版の出典欠落・版の混在を拒否する', () => {
  const result = snapshot([saved(first, sources())]);
  const selection = { scope, version: first };
  const work = parsed(result);
  for (const cells of [[], ['before.events', 'before.events'], ['before.events', 'after.other']]) {
    assert.equal(selectReportRows(work, { ...selection, cells }), undefined);
  }
  assert.equal(selectReportRows(work, { ...selection, cells: reportCells }).selectedCount, 4);

  const missing = structuredClone(result);
  missing.drafts[0].cited_content.pop();
  assert.equal(parseSheet(scope, missing), undefined);
  const mixed = structuredClone(result);
  mixed.drafts[0].cited_sources[1].source = result.sources[1].evidence.source;
  assert.equal(parseSheet(scope, mixed), undefined);
});

test('実測ゼロと未取得を区別し、上限の十進整数を変換せずCSVまで保持する', () => {
  const zero = sources('zero');
  zero[1].content.events.value = '18446744073709551615';
  const comparison = { ...both, events: 'increased', assessment: 'other_changes' };
  const work = parsed(snapshot([saved(first, zero, comparison), saved(revised, sources('unavailable', 2), pending)]));
  const cells = ['after.events', 'after.receptions'];
  const measured = selectReportRows(work, { scope, version: first, cells });
  assert.deepEqual(measured.rows.map(({ state, value }) => [state, value]), [
    ['measured', '18446744073709551615'], ['measured', '0'],
  ]);
  assert.match(reportCsv(measured), /,件,measured,18446744073709551615\r\n.*?,件,measured,0\r\n$/);

  const missing = selectReportRows(work, { scope, version: revised, cells: ['after.receptions'] });
  assert.equal(missing.rows[0].state, 'not_acquired');
  assert.equal(missing.rows[0].value, null);
  assert.match(reportCsv(missing), /,件,not_acquired,\r\n$/);
});

test('日本語のCSVはBOMを付けず、CRLFと引用符で改行・カンマ・引用符を保持する', () => {
  const data = sources();
  data[0].evidence.locator = '架空,"原本"\r\n次行';
  data[0].evidence.published_at = '2026-12-16T08:55:00+09:00';
  data[0].evidence.usage_terms = '社内のみ\n手動比較';
  const input = snapshot([saved(first, data)]);
  // 同じ出典の別版にある掲載条件を取り違えず、保存時の版だけを出力する。
  const original = input.drafts[0].cited_sources[0].source;
  const latest = input.sources[0].evidence.source;
  assert.equal(original.source_id, latest.source_id);
  assert.notEqual(original.revision, latest.revision);
  const work = parsed(input);
  const csv = reportCsv(selectReportRows(work, { scope, version: first, cells: ['before.events'] }));
  const expected = [
    '事業ID,目的,仕事ID,報告ID,報告版,対象ID,時期,指標,指標定義,開始日時（以上）,終了日時（未満）,UTCオフセット,出典ID,出典版,所在,取得日時,公開日時,利用条件,単位,状態,値',
    '00000000-0000-4000-8000-000000000401,client_operations,00000000-0000-4000-8000-000000000402,00000000-0000-4000-8000-000000000403,1,00000000-0000-4000-8000-000000000301,前期,イベント,問い合わせフォームの送信完了イベント数,2026-12-01T00:00:00+09:00,2026-12-08T00:00:00+09:00,UTC+09:00,00000000-0000-4000-8000-000000000302,1,"架空,""原本""\r\n次行",2026-12-16T09:00:00+09:00,2026-12-16T08:55:00+09:00,"社内のみ\n手動比較",件,measured,20',
    '',
  ].join('\r\n');
  assert.equal(csv, expected);
  const bytes = new TextEncoder().encode(csv);
  assert.notDeepEqual([...bytes.subarray(0, 3)], [0xef, 0xbb, 0xbf]);
  assert.equal(new TextDecoder('utf-8', { fatal: true }).decode(bytes), expected);
});

test('式に見える選択行が一つでもあればCSV全体を保留し、その文字列を明細に保持する', () => {
  for (const suspicious of ['=1', ' +1', '\t-1', '\r@表', '\n表', '\u200B\uFEFF　＝１', '＠表', '−1']) {
    const data = sources();
    data[1].evidence.usage_terms = suspicious;
    const work = parsed(snapshot([saved(first, data)]));
    const chosen = selectReportRows(work, { scope, version: first, cells: reportCells });
    assert.equal(chosen.rows[2].usageTerms, suspicious);
    assert.equal(reportCsv(chosen), undefined);
    const before = selectReportRows(work, { scope, version: first, cells: ['before.events'] });
    assert.match(reportCsv(before), /架空資料の比較用/);
  }
});

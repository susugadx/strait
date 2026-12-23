import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { readWork } from '../src/api.ts';
import { parseSheet } from '../src/read-sheet.ts';
import {
  reportCheckBasis, reportCheckInput, reportVerdict, sameReadingVersion, sameReportBasis,
} from '../src/report-check.ts';
import { resolveSheet, sourceRefs } from '../src/sheet.ts';

const id = suffix => '00000000-0000-4000-8000-000000000' + suffix;
const scope = { purpose: 'client_operations', business_id: id('401'), work_id: id('402') };
const version = { artifact_id: id('403'), revision: 1 };
const afterReceptions = { scope, selection: version, cell: 'after.receptions' };

function fixture(name) {
  const path = '../../crates/strait-contract/tests/fixtures/report/' + name + '.json';
  return JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));
}

function evidence(source, period) {
  return {
    source, period, locator: '架空の受付集計', acquired_at: '2026-12-16T09:00:00+09:00',
    published_at: null, usage_terms: '架空資料の比較用',
  };
}

function measured(value) {
  return { state: 'measured', value };
}

function materials(revision, receipts, finality) {
  const draft = fixture('draft');
  const before = fixture('before');
  const after = fixture('after');
  after.receptions = receipts === null ? { state: 'not_acquired' } : measured(receipts);
  const receptionChange = receipts === null ? 'unknown' : receipts === '8' ? 'unchanged'
    : BigInt(receipts) < 8n ? 'decreased' : 'increased';
  const comparison = {
    events: 'decreased', receptions: receptionChange,
    assessment: {
      unknown: 'pending', unchanged: 'check_measurement', decreased: 'both_decreased_cause_unknown', increased: 'other_changes',
    }[receptionChange],
  };
  draft.after.revision = revision;
  const sources = [before, after].map((content, i) => ({
    content, evidence: evidence(i === 0 ? draft.before : draft.after, content.period),
  }));
  if (!finality) return { sources, comparison };
  after.unit_cost_sources = { cost: { source_id: id('304'), revision }, receptions: { source_id: id('305'), revision } };
  const detail = (name, unit, observation) => ({
    evidence: evidence(after.unit_cost_sources[name], after.period),
    content: { subject_id: after.subject_id, reception_definition: after.reception_definition, unit, observation },
  });
  const unit_cost = {
    cost: detail('cost', '円', { ...measured('12000'), finality: 'final' }),
    receptions: detail('receptions', '件', receipts === null ? after.receptions : { ...after.receptions, finality }),
    result: receipts === null ? { state: 'not_acquired' }
      : receipts === '0' ? { state: 'zero_receptions' }
        : { state: 'calculated', quotient_yen: String(12000n / BigInt(receipts)),
          remainder_yen: String(12000n % BigInt(receipts)), finality },
  };
  return { sources, comparison, unit_cost };
}

function snapshot(latest, saved = materials(1, '8', 'final')) {
  const [before, after] = saved.sources.map(item => item.evidence.source);
  return {
    operation: 'read_work', scope, objective: '架空の顧客報告', ...latest,
    drafts: [{
      ...version, draft: { ...fixture('draft'), body: '実受付8件', before, after },
      cited_content: saved.sources.map(item => item.content), cited_sources: saved.sources.map(item => item.evidence),
      comparison: saved.comparison, ...(saved.unit_cost && { unit_cost: saved.unit_cost }),
    }],
  };
}

function parsed(response) {
  const work = parseSheet(scope, response);
  assert.ok(work);
  return work;
}

test('同じ8件でも前期と後期を区別し、引用を訂正後に変えた本文の8件だけが後期の5件と不一致になる', () => {
  const response = snapshot(materials(2, '5', 'final'));
  const work = parsed(response);
  const original = reportCheckBasis(work, afterReceptions);
  assert.equal(reportVerdict(measured('8'), original.editor, original.editor), 'match');
  assert.ok(sameReadingVersion(original.editor, original.saved));
  assert.equal(original.latest.row.value, '5');

  const edit = { refs: sourceRefs(work.latest), text: { body: '実受付8件。集計経路を点検する。' } };
  const choice = { ...afterReceptions, edit };
  const checked = reportCheckBasis(work, choice);
  assert.equal(checked.editor.row.value, '5');
  assert.equal(checked.editor.row.sourceRevision, 2);
  assert.equal(checked.editor.detail.sourceRevision, 2);
  assert.equal(checked.saved.row.sourceRevision, 1);
  assert.equal(checked.saved.detail.sourceRevision, 1);
  assert.equal(checked.savedVersion.revision, 1);
  assert.ok(sameReadingVersion(checked.editor, checked.latest));
  assert.equal(reportVerdict(measured('8'), checked.editor, checked.editor), 'mismatch');
  assert.equal(reportVerdict(measured('5'), checked.editor, checked.editor), 'match');
  assert.equal(reportVerdict(measured('8'), checked.editor, checked.saved), 'match');
  assert.equal(edit.text.body, '実受付8件。集計経路を点検する。');
  assert.equal(work.drafts[0].draft.body, '実受付8件');

  const before = reportCheckBasis(work, { ...choice, cell: 'before.receptions' });
  assert.equal(before.editor.row.value, '8');
  assert.ok(sameReadingVersion(before.editor, before.saved));
  assert.equal(reportVerdict(measured('8'), before.editor, before.editor), 'match');
  assert.equal(reportVerdict(measured('8'), checked.editor, before.editor), 'unknown');
  const events = reportCheckBasis(work, { ...choice, cell: 'after.events' });
  assert.equal(events.editor.row.value, '10');
  assert.equal(events.editor.detail, undefined);
  assert.equal(reportVerdict(measured('10'), checked.editor, events.editor), 'unknown');
});

test('実測ゼロ、未取得、暫定、確定、明細なしの情報を区別する', () => {
  const inputZero = reportCheckInput('measured', '0');
  const inputMissing = reportCheckInput('not_acquired', '0');
  assert.deepEqual(inputZero, measured('0'));
  assert.deepEqual(inputMissing, { state: 'not_acquired' });
  for (const [count, finality, expectedZero, expectedMissing] of [
    ['0', 'final', 'match', 'mismatch'],
    [null, 'final', 'mismatch', 'match'],
    ['8', 'provisional', 'mismatch', 'mismatch'],
    ['8', 'final', 'mismatch', 'mismatch'],
    ['8', undefined, 'mismatch', 'mismatch'],
  ]) {
    const work = parsed(snapshot(materials(2, count, finality)));
    const check = reportCheckBasis(work, { ...afterReceptions, selection: 'new' });
    const reading = check.editor;
    assert.equal(reading.row.value, count);
    assert.equal(reading.detail?.finality, count === null ? null : finality);
    assert.equal(reportVerdict(inputZero, reading, reading), expectedZero);
    assert.equal(reportVerdict(inputMissing, reading, reading), expectedMissing);
    if (count === '8') assert.equal(reportVerdict(measured('8'), reading, reading), 'match');
  }
});

test('十進の件数は文字列のまま扱い、空欄・小数・上限超過を受け付けない', () => {
  const wide = '18446744073709551615';
  assert.deepEqual(reportCheckInput('measured', wide), measured(wide));
  for (const value of ['', '00', '8.0', '+8', '-8', '８', '8件', ' 8', '8e0', '18446744073709551616']) {
    assert.equal(reportCheckInput('measured', value), undefined);
  }
  assert.equal(reportCheckInput('', '8'), undefined);
  const work = parsed(snapshot(materials(2, wide)));
  const { editor } = reportCheckBasis(work, { ...afterReceptions, selection: 'new' });
  assert.equal(reportVerdict(measured(wide), editor, editor), 'match');
  assert.equal(reportVerdict(measured('18446744073709551614'), editor, editor), 'mismatch');
});

test('数値が等しくても期間・対象・定義が違う保存時と最新の行は比較できない', () => {
  const changes = [
    observations => { for (const row of observations) row.subject_id = id('406'); },
    observations => { for (const row of observations) row.reception_definition = '架空の電話受付のみ'; },
    ([before, after]) => {
      before.period.start_at = '2026-11-24T00:00:00+09:00';
      before.period.end_at = after.period.start_at = '2026-12-01T00:00:00+09:00';
      after.period.end_at = '2026-12-08T00:00:00+09:00';
    },
  ];
  for (const change of changes) {
    const latest = materials(2, '8');
    latest.sources[0].evidence.source.revision = 2;
    change(latest.sources.map(item => item.content));
    const { editor, saved, latest: newReading } = reportCheckBasis(parsed(snapshot(latest)), afterReceptions);
    assert.equal(reportVerdict(measured('8'), editor, saved), 'match');
    assert.equal(newReading.row.value, editor.row.value);
    assert.equal(reportVerdict(measured('8'), editor, newReading), 'unknown');
  }
});

test('集計出典IDだけが違う同じ値の行は別系列として扱う', () => {
  const latest = materials(1, '8');
  latest.sources[1].evidence.source.source_id = id('407');
  const work = parsed(snapshot(latest, materials(1, '8')));
  const basis = reportCheckBasis(work, afterReceptions);
  assert.deepEqual(basis.latest.row, { ...basis.editor.row, sourceId: id('407') });
  assert.equal(reportVerdict(measured('8'), basis.editor, basis.saved), 'match');
  assert.equal(sameReadingVersion(basis.editor, basis.latest), false);
  assert.equal(reportVerdict(measured('8'), basis.editor, basis.latest), 'unknown');
});

test('再読で版が替わると、件数が等しくても照合を中止する。保留の保存版を編集中の根拠にしない', () => {
  const ready = snapshot(materials(2, '5', 'final'));
  const work = parsed(ready);
  const edit = { refs: sourceRefs(work.latest), text: { body: '実受付8件' } };
  const choice = { ...afterReceptions, edit };
  const expected = reportCheckBasis(work, choice);
  assert.ok(sameReportBasis(expected, reportCheckBasis(parsed(structuredClone(ready)), choice)));
  assert.equal(reportCheckBasis(parsed(snapshot(materials(3, '5', 'final'))), choice), undefined);

  const latestAnotherBefore = materials(2, '5', 'final');
  latestAnotherBefore.sources[0].evidence.source.revision = 2;
  const newChoice = { ...afterReceptions, selection: 'new' };
  assert.equal(sameReportBasis(reportCheckBasis(work, newChoice),
    reportCheckBasis(parsed(snapshot(latestAnotherBefore)), newChoice)), false);

  const { unit_cost, ...waitingShape } = ready;
  const waiting = parsed({ ...waitingShape, current_status: 'waiting', sources: [], comparison: null });
  assert.ok(resolveSheet(waiting, version, edit).original);
  assert.equal(resolveSheet(waiting, version, edit).references, undefined);
  assert.equal(reportCheckBasis(waiting, choice), undefined);
  assert.equal(reportCheckBasis(waiting, afterReceptions).editor.row.value, '8');

  const archived = parsed({ ...ready, drafts: [...ready.drafts, { ...ready.drafts[0], revision: 2 }] });
  assert.equal(reportCheckBasis(archived, afterReceptions), undefined);
});

test('read_workが権限拒否、別事業・別仕事、資料不整合を返した応答は照合に使えない', async t => {
  const ready = snapshot(materials(2, '5'));
  let reply = { status: 'ok', result: ready };
  t.mock.method(globalThis, 'fetch', async () => Response.json(reply));
  const read = () => readWork('d3'.repeat(32), scope);
  assert.ok(reportCheckBasis(await read(), afterReceptions));
  for (const otherScope of [{ ...scope, business_id: id('405') }, { ...scope, work_id: id('405') }]) {
    assert.equal(reportCheckBasis(parsed(ready), { ...afterReceptions, scope: otherScope }), undefined);
    reply = { status: 'ok', result: { ...ready, scope: otherScope } };
    await assert.rejects(read, { code: 'unavailable' });
  }
  const invalid = structuredClone(ready);
  invalid.sources[1].content.unit = '円';
  reply = { status: 'ok', result: invalid };
  await assert.rejects(read, { code: 'unavailable' });
  reply = { status: 'error', code: 'denied' };
  await assert.rejects(read, { code: 'denied' });
});

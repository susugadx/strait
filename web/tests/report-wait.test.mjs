import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { readWork } from '../src/api.ts';
import { reportCells, selectReportRows } from '../src/report-rows.ts';
import { buildDraft, resolveSheet, sourceRefs } from '../src/sheet.ts';
import { unitCsv } from '../src/unit-export.ts';

const id = value => '00000000-0000-4000-8000-000000000' + value;
const scope = { business_id: id('401'), purpose: 'client_operations', work_id: id('402') };
const saved = { artifact_id: id('403'), revision: 2 };
const previous = { ...saved, revision: 1 };
const token = 'd3'.repeat(32);
const text = { body: '編集中の架空の報告文' };

function fixture(name) {
  const path = '../../crates/strait-contract/tests/fixtures/report/' + name + '.json';
  return JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));
}

function evidence(source, period) {
  return {
    source, period, acquired_at: '2026-12-16T09:00:00+09:00', published_at: null,
    locator: '架空資料', usage_terms: '架空資料の比較用',
  };
}

function snapshot(revision, file) {
  const draft = fixture('draft');
  draft.after.revision = revision;
  const before = fixture('before');
  const after = fixture(file);
  const version = {
    draft,
    cited_sources: [evidence(draft.before, before.period), evidence(draft.after, after.period)],
    cited_content: [before, after],
    comparison: { events: 'decreased', receptions: 'decreased', assessment: 'both_decreased_cause_unknown' },
  };
  if (revision === 1) return version;
  after.unit_cost_sources = { cost: { source_id: id('304'), revision }, receptions: { source_id: id('305'), revision } };
  const detail = (key, unit, value) => ({
    evidence: evidence(after.unit_cost_sources[key], after.period),
    content: {
      subject_id: after.subject_id, reception_definition: after.reception_definition, unit,
      observation: { state: 'measured', value, finality: 'final' },
    },
  });
  version.unit_cost = {
    cost: detail('cost', '円', '12000'),
    receptions: detail('receptions', '件', after.receptions.value),
    result: { state: 'calculated', quotient_yen: String(12000 / Number(after.receptions.value)), remainder_yen: '0', finality: 'final' },
  };
  return version;
}

function waitingReport() {
  return {
    operation: 'read_work', scope, objective: '架空の報告作業',
    current_status: 'waiting', sources: [], comparison: null,
    drafts: [{ ...previous, ...snapshot(1, 'after') }, { ...saved, ...snapshot(2, 'corrected') }],
    can_record_action: true,
    actions: [{
      ...saved, action_id: id('404'), disposition: 'deferred', note: '架空の点検結果を待つ',
      implementation_id: null, performed_at: null,
      recorded_at: '2026-12-16T09:00:00+09:00', review_at: '2026-12-19T09:00:00+09:00',
    }],
  };
}

function readyReport(waiting, version) {
  const { current_status, ...ready } = waiting;
  return {
    ...ready,
    sources: version.cited_sources.map((item, i) => ({ evidence: item, content: version.cited_content[i] })),
    comparison: version.comparison, unit_cost: version.unit_cost,
  };
}

function mockRead(t, initial) {
  let result = initial;
  t.mock.method(globalThis, 'fetch', async () => Response.json({ status: 'ok', result }));
  return (next = initial) => {
    result = next;
    return readWork(token, result.scope);
  };
}

test('最新資料の待機中も、保存版の引用・改訂・施策・出力を利用できる', async t => {
  const waiting = waitingReport();
  const read = mockRead(t, waiting);
  const work = await read();
  const ready = await read(readyReport(waiting, waiting.drafts[1]));
  assert.equal(work.latest, null);
  assert.deepEqual(work.drafts, ready.drafts);
  assert.equal(work.canRecordAction, true);
  assert.deepEqual(work.drafts[1].actions, [waiting.actions]);
  const form = resolveSheet(work, saved);
  const edit = { refs: sourceRefs(form.references), text };
  assert.deepEqual(buildDraft(form, edit), { ...waiting.drafts[1].draft, ...text });
  assert.equal(buildDraft(resolveSheet(work, 'new'), edit), undefined);

  assert.equal(unitCsv(work), undefined);
  assert.ok(unitCsv(ready));
  assert.ok(unitCsv(work, saved));
  assert.equal(unitCsv(work, saved), unitCsv(ready, saved));
  assert.equal(unitCsv(work, previous), undefined);
  const selection = { scope, version: saved, cells: reportCells };
  const rows = selectReportRows(work, selection);
  assert.equal(rows?.rows.find(row => row.cell === 'after.receptions')?.value, '5');
  assert.deepEqual(rows, selectReportRows(ready, selection));
});

test('待機と復帰をまたいでも編集中の報告の引用先は明示操作まで変わらない', async t => {
  const waiting = waitingReport();
  const read = mockRead(t, waiting);
  const current = await read(readyReport(waiting, snapshot(3, 'corrected')));
  const edit = { refs: sourceRefs(current.latest), text };
  const pending = await read();
  const corrected = await read(readyReport(waiting, snapshot(4, 'corrected')));

  for (const selection of ['new', saved]) {
    assert.equal(resolveSheet(pending, selection, edit).references, undefined);
    assert.equal(buildDraft(resolveSheet(pending, selection, edit), edit), undefined);
    assert.equal(resolveSheet(corrected, selection, edit).references, undefined);
    const resumed = buildDraft(resolveSheet(current, selection, edit), edit);
    if (selection === 'new') assert.equal(resumed, undefined); // 残りの必須欄が空。
    else {
      assert.deepEqual(resumed?.after, edit.refs[1]);
      assert.equal(resumed?.body, text.body);
    }
  }
  assert.equal(resolveSheet(pending, saved).original, pending.drafts[1].references);
  const restored = { ...edit, refs: sourceRefs(pending.drafts[1].references) };
  assert.deepEqual(buildDraft(resolveSheet(pending, saved, restored), restored), { ...waiting.drafts[1].draft, ...text });
  assert.deepEqual(buildDraft(resolveSheet(corrected, saved, restored), restored), { ...waiting.drafts[1].draft, ...text });
});

test('待機の形式に合わない応答や保存版同士の不整合は読取で拒否する', async t => {
  const waiting = waitingReport();
  const read = mockRead(t, waiting);
  const ready = readyReport(waiting, waiting.drafts[1]);
  assert.ok((await read(ready)).latest);
  const { current_status, ...missingStatus } = waiting;
  for (const invalid of [
    missingStatus,
    { ...waiting, current_status: null },
    { ...waiting, current_status: 'ready' },
    { ...waiting, sources: ready.sources },
    { ...waiting, comparison: ready.comparison },
    { ...waiting, unit_cost: null },
    { ...waiting, unit_cost_sources: null },
    { ...waiting, previous_sources: [] },
    { ...waiting, scope: { ...scope, purpose: 'acquisition' } },
    { ...waiting, actions: [{ ...waiting.actions[0], revision: 3 }] },
  ]) {
    await assert.rejects(read(invalid), { code: 'unavailable' });
  }
  // 各版の単価は正常でも、同じ明細版に別の内容が付いていれば受け取らない。
  const inconsistent = structuredClone(waiting.drafts[1]);
  inconsistent.revision++;
  inconsistent.unit_cost.cost.evidence.locator = '異なる架空資料';
  await assert.rejects(read({ ...waiting, drafts: [...waiting.drafts, inconsistent] }), { code: 'unavailable' });
});

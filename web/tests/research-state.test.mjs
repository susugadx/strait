import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { isId } from '../src/contract.ts';
import { researchId, researchReceipt, researchRequest, researchStatus } from '../src/research-state.ts';

const fixture = name => JSON.parse(readFileSync(new URL(
  '../../crates/strait-contract/tests/fixtures/request_research.' + name + '.json', import.meta.url,
)));
const { scope, period, target } = fixture('request');
const work = { scope, period, target, operation: 'read_work', candidates: [], metrics: [], drafts: [] };
const receipt = fixture('response').result;

test('受付は表示用の絞り込みとは別の仕事の条件を使い、応答が途切れたときは同一要求を再送する', () => {
  const original = researchRequest(work, null);
  assert.ok(isId(original.request_id));
  assert.deepEqual(original, { ...fixture('request'), request_id: original.request_id });
  assert.notEqual(original.scope, work.scope);
  assert.notEqual(original.target, work.target);
  assert.notEqual(original.period, work.period);
  const revised = { ...work, target: { ...target, region: '別の架空市' }, period: { ...period, end_at: period.start_at } };
  const retry = researchRequest(revised, original);
  assert.equal(retry, original);
  assert.deepEqual(retry, { ...fixture('request'), request_id: original.request_id });
  const next = researchRequest(revised, null);
  assert.notEqual(next.request_id, original.request_id);
  assert.deepEqual(next.target, revised.target);
  assert.deepEqual(next.period, revised.period);
});

test('受付の応答を対応する要求に結び、状態確認用の受付 ID を受け取る', () => {
  const request = fixture('request');
  assert.equal(researchReceipt(receipt, request), receipt.run_id);
  for (const mismatch of [
    { operation: 'read_research' }, { request_id: crypto.randomUUID() }, { run_id: '' }, { run_id: null },
  ]) assert.equal(researchReceipt({ ...receipt, ...mismatch }, request), null);
});

test('受付 ID は画面を開き直した後にも手動入力でき、UUID 以外は送らない', () => {
  const id = 'abababab-1234-4321-8765-abababababab';
  assert.equal(researchId(' ' + id.toUpperCase() + '\n'), id);
  for (const invalid of ['', '00000000-0000-0000-0000-000000000000', id + '?token=secret', id.slice(0, -1)]) {
    assert.equal(researchId(invalid), null);
  }
});

const readReply = { operation: 'read_research', scope, run_id: receipt.run_id };

test('待機・処理中・結果不明には件数を表示せず、完了時だけ当時の件数を表示できる', () => {
  for (const state of ['pending', 'leased', 'unknown']) {
    assert.deepEqual(researchStatus({ ...readReply, state }, receipt.run_id), { state });
    assert.equal(researchStatus({ ...readReply, state, candidate_count: 0 }, receipt.run_id), null);
  }
  for (const source_count of [1, 2]) {
    const done = { state: 'done', candidate_count: 2, source_count };
    assert.deepEqual(researchStatus({ ...readReply, ...done }, receipt.run_id), done);
  }
});

test('別の受付、種類違い、完了の件数欠落や不正な値は表示に使わない', () => {
  const done = { ...readReply, state: 'done', candidate_count: 2, source_count: 2 };
  for (const mismatch of [
    { run_id: crypto.randomUUID() }, { operation: 'request_research' }, { state: 'completed' },
    { candidate_count: 0 }, { candidate_count: '2' }, { source_count: 0 }, { source_count: 1.5 }, { source_count: undefined },
  ]) assert.equal(researchStatus({ ...done, ...mismatch }, receipt.run_id), null);
  assert.deepEqual(researchStatus(done, receipt.run_id), { state: 'done', candidate_count: 2, source_count: 2 });
});

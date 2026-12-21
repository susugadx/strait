import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { readWork } from '../src/api.ts';
import { buildDraft, resolveSheet, sourceRefs } from '../src/sheet.ts';

function fixture(name) {
  return JSON.parse(readFileSync(new URL(`../../crates/strait-contract/tests/fixtures/${name}.json`, import.meta.url), 'utf8'));
}

const base = fixture('read_work.response').result;
const scope = { ...base.scope, purpose: 'client_operations' };
const draft = fixture('report/draft');
const artifact_id = '00000000-0000-4000-8000-000000000099';
const missing = { state: 'not_acquired' };
const zero = { state: 'zero_receptions' };
const measured = (value, finality = 'final') => ({ state: 'measured', value, finality });
const calculated = (quotient_yen, remainder_yen = '0', finality = 'final') =>
  ({ state: 'calculated', quotient_yen, remainder_yen, finality });

function mockRead(t) {
  let result;
  t.mock.method(globalThis, 'fetch', async () => Response.json({ status: 'ok', result }));
  return work => {
    result = work;
    return readWork('d3'.repeat(32), work.scope);
  };
}

function evidence(source, period, locator = '架空の受付集計') {
  return { ...base.candidates[0].evidence[0], source: { ...source }, period: structuredClone(period), locator };
}

// 架空の前期は実受付8件。イベントはどの例も20件から10件へ減少する。
function comparison(receptions) {
  if (receptions.state === 'not_acquired') return { events: 'decreased', receptions: 'unknown', assessment: 'pending' };
  if (receptions.value === '8') return { events: 'decreased', receptions: 'unchanged', assessment: 'check_measurement' };
  if (BigInt(receptions.value) > 8n) return { events: 'decreased', receptions: 'increased', assessment: 'other_changes' };
  return { events: 'decreased', receptions: 'decreased', assessment: 'both_decreased_cause_unknown' };
}

function report({ revision = 3, costRevision = 1, receptionRevision = 2,
  cost = measured('12000'), receptions = measured('8'), result = calculated('1500') } = {}) {
  const before = fixture('report/before');
  const after = fixture('report/after');
  after.receptions = receptions.state === 'measured' ? { state: receptions.state, value: receptions.value } : { ...missing };
  const refs = {
    cost: { source_id: '00000000-0000-4000-8000-000000000304', revision: costRevision },
    receptions: { source_id: '00000000-0000-4000-8000-000000000305', revision: receptionRevision },
  };
  after.unit_cost_sources = refs;
  function detail(source, locator, unit, observation) {
    return {
      evidence: evidence(source, after.period, locator),
      content: { subject_id: after.subject_id, reception_definition: after.reception_definition, unit, observation: { ...observation } },
    };
  }
  return {
    operation: 'read_work', scope, objective: '架空の受付費用', drafts: [],
    sources: [
      { evidence: evidence(draft.before, before.period), content: before },
      { evidence: evidence({ ...draft.after, revision }, after.period), content: after },
    ],
    comparison: comparison(receptions),
    unit_cost: {
      cost: detail(refs.cost, '架空の費用明細', '円', cost),
      receptions: detail(refs.receptions, '架空の実受付明細', '件', receptions),
      result: { ...result },
    },
  };
}

function legacy(revision = 1) {
  const work = report({ revision });
  delete work.unit_cost;
  delete work.sources[1].content.unit_cost_sources;
  return work;
}

function saved({ sources, comparison, unit_cost }, revision = 1) {
  return {
    artifact_id, revision, draft: { ...draft, after: sources[1].evidence.source }, comparison, unit_cost,
    cited_sources: sources.map(item => item.evidence), cited_content: sources.map(item => item.content),
  };
}

test('単価のない旧版、暫定6件、確定8件、訂正5件、費用だけの訂正を各引用版で開く', async t => {
  const read = mockRead(t);
  const provisional = report({ revision: 2, receptionRevision: 1,
    receptions: measured('6', 'provisional'), result: calculated('2000', '0', 'provisional') });
  const corrected = { receptionRevision: 3, receptions: measured('5') };
  const current = report({ ...corrected, revision: 5, costRevision: 2, cost: measured('13001'), result: calculated('2600', '1') });
  current.drafts = [legacy(), provisional, report(), report({ ...corrected, revision: 4, result: calculated('2400') })]
    .map((work, i) => saved(work, i + 1));
  const sheet = await read(current);
  assert.deepEqual(sheet.latest.unit_cost, current.unit_cost);
  assert.deepEqual(sheet.drafts.map(item => item.references.unit_cost), current.drafts.map(item => item.unit_cost));
  assert.equal(Object.hasOwn(sheet.drafts[0].references, 'unit_cost'), false);
  const selection = { artifact_id, revision: 3 };
  const original = resolveSheet(sheet, selection);
  assert.deepEqual(original.references.unit_cost.result, calculated('1500'));
  const edit = { refs: sourceRefs(sheet.latest), text: { body: '訂正版を確認' } };
  const changed = resolveSheet(sheet, selection, edit);
  assert.deepEqual(changed.references.unit_cost, current.unit_cost);
  assert.deepEqual(buildDraft(changed, edit), { ...draft, body: edit.text.body, after: { ...draft.after, revision: 5 } });
  assert.deepEqual(buildDraft(original), current.drafts[2].draft);
  assert.equal(Object.hasOwn((await read(legacy())).latest, 'unit_cost'), false);
});

test('0円、0件、未取得と暫定の優先順、整数の上限と余りを保持する', async t => {
  const read = mockRead(t);
  const max = '18446744073709551615';
  for (const [cost, receptions, result] of [
    [measured('0'), measured('8'), calculated('0')],
    [measured('0'), measured('0'), zero],
    [missing, measured('0'), missing],
    [measured('0'), missing, missing],
    [missing, missing, missing],
    [measured('10', 'provisional'), measured('3'), calculated('3', '1', 'provisional')],
    [measured(max), measured('1'), calculated(max)],
    [measured(max), measured('2'), calculated('9223372036854775807', '1')],
    [measured('18446744073709551614'), measured(max), calculated('0', '18446744073709551614')],
  ]) {
    const work = report({ cost, receptions, result });
    assert.deepEqual((await read(work)).latest.unit_cost, work.unit_cost);
  }
});

test('UTC表記と末尾ゼロの違いは許し、同じミリ秒でも期間が違えば拒否する', async t => {
  const read = mockRead(t);
  const work = report();
  const { cost, receptions } = work.unit_cost;
  for (const item of [...work.sources, cost, receptions]) {
    for (const period of [item.evidence.period, item.content.period].filter(Boolean)) {
      period.time_zone = '+00:00';
      period.start_at = period.start_at.slice(0, 19) + '.000010+00:00';
      period.end_at = period.end_at.slice(0, 19) + '.000010+00:00';
    }
    item.evidence.period.start_at = item.evidence.period.start_at.slice(0, 19) + '.00001Z';
  }
  assert.deepEqual((await read(work)).latest.unit_cost, work.unit_cost);
  cost.evidence.period.start_at = '2026-12-08T00:00:00.000011Z';
  await assert.rejects(read(work), { code: 'unavailable' });
});

test('単価と明細参照の片落ち、明細と集計や結果の取り違いが1件でもあれば最新・保存とも応答全体を拒否', async t => {
  const read = mockRead(t);
  for (const change of [
    w => { w.unit_cost = null; },
    w => { delete w.unit_cost; },
    (w, after) => { after.unit_cost_sources = null; },
    (w, after) => { delete after.unit_cost_sources; },
    (w, after) => { delete after.unit_cost_sources.cost; },
    (w, after) => { w.sources[0].content.unit_cost_sources = after.unit_cost_sources; },
    (w, after) => { after.unit_cost_sources.receptions.revision++; },
    (w, after, u) => { after.unit_cost_sources.cost.source_id = u.cost.evidence.source.source_id = draft.after.source_id; },
    (w, after, u) => { after.unit_cost_sources.cost.source_id = u.cost.evidence.source.source_id = u.receptions.evidence.source.source_id; },
    (w, after, u) => { delete u.receptions; },
    (w, after, u) => { u.cost.evidence.source.revision++; },
    (w, after, u) => { u.cost.evidence.period.time_zone = '+08:00'; },
    (w, after, u) => { u.receptions.evidence.period = null; },
    w => { w.sources[1].evidence.period.end_at = '2026-12-14T00:00:00+09:00'; },
    (w, after, u) => { u.cost.evidence.usage_terms = '別条件'; },
    (w, after, u) => { u.receptions.content.subject_id = draft.before.source_id; },
    (w, after, u) => { u.cost.content.reception_definition = '別定義'; },
    (w, after, u) => { u.cost.content.unit = '件'; },
    (w, after) => { after.receptions.value = '7'; },
    (w, after) => { after.receptions = missing; },
    (w, after, u) => { u.cost.content.observation.finality = 'provisional'; },
    (w, after, u) => { u.receptions.content.observation.finality = 'unknown'; },
    (w, after, u) => { u.result = calculated('1499', '8'); },
    (w, after, u) => { u.result.remainder_yen = '1'; },
    (w, after, u) => { u.result = zero; },
    (w, after, u) => { u.result = missing; },
    (w, after, u) => { u.result.extra = '未定義'; },
  ]) {
    const invalid = report();
    change(invalid, invalid.sources[1].content, invalid.unit_cost);
    await assert.rejects(read(invalid), { code: 'unavailable' }, change.toString());
    await assert.rejects(read({ ...legacy(), drafts: [saved(invalid)] }), { code: 'unavailable' }, change.toString());
  }
});

test('不正な十進数、丸めで同じ値に見える商、未取得とゼロの混同を拒否', async t => {
  const read = mockRead(t);
  for (const value of [12000, '012000', '+12000', '12000.0', '12e3', '18446744073709551616']) {
    await assert.rejects(read(report({ cost: measured(value) })), { code: 'unavailable' });
  }
  for (const work of [
    report({ cost: measured('18446744073709551615'), receptions: measured('2'), result: calculated('9223372036854775808', '1') }),
    report({ cost: missing, receptions: measured('0'), result: zero }),
    report({ receptions: measured('0'), result: missing }),
    report({ receptions: missing, result: { ...missing, quotient_yen: '0' } }),
    report({ cost: { ...missing, finality: 'final' }, result: missing }),
  ]) await assert.rejects(read(work), { code: 'unavailable' });
});

test('各組の計算が合っていても同じ版の単価の有無、参照先、明細の金額・状態が矛盾すれば拒否', async t => {
  const read = mockRead(t);
  const current = report();
  current.drafts = [saved(report())];
  await read(current);
  for (const previous of [
    legacy(3), report({ costRevision: 2 }),
    report({ revision: 2, cost: measured('8000'), result: calculated('1000') }),
    report({ revision: 2, receptions: measured('8', 'provisional'), result: calculated('1500', '0', 'provisional') }),
  ]) {
    await read(previous);
    await assert.rejects(read({ ...current, drafts: [saved(previous)] }), { code: 'unavailable' });
  }
});

test('前期も単価なしの集計も、同じ出典版の件数・定義・根拠は保存版と一致する', async t => {
  const read = mockRead(t);
  for (const previous of [report, legacy]) {
    const current = previous();
    for (const change of [
      row => { row.sources[0].content.receptions.value = '9';
        row.comparison = { events: 'decreased', receptions: 'decreased', assessment: 'both_decreased_cause_unknown' }; },
      row => { row.sources[0].content.events.value = '21'; },
      row => { row.sources[0].evidence.locator = '別の集計'; },
      row => { row.sources[0].evidence.usage_terms = '異なる利用条件'; },
      row => { row.sources[0].evidence.acquired_at = '2026-12-16T00:00:00.000001Z'; },
      row => { row.sources[0].evidence.published_at = '2026-12-15T00:00:00Z'; },
      row => { row.sources.forEach(item => { item.content.event_definition = '別のイベント'; }); },
    ]) {
      const other = previous();
      change(other);
      await read(other);
      await assert.rejects(read({ ...current, drafts: [saved(other)] }), { code: 'unavailable' });
    }
  }
  const prior = legacy();
  prior.sources[1].content.receptions.value = '7';
  prior.comparison = comparison(measured('7'));
  await assert.rejects(read({ ...legacy(), drafts: [saved(prior)] }), { code: 'unavailable' });
  await read({ ...legacy(2), drafts: [saved(prior)] });
});

test('同版の集計と明細で時刻表記の違いは許し、1マイクロ秒と集計時差の違いは拒否', async t => {
  const read = mockRead(t);
  const current = report();
  const other = report();
  const records = row => [...row.sources, row.unit_cost.cost, row.unit_cost.receptions];
  for (const { evidence } of records(current)) evidence.acquired_at = '2026-12-16T00:00:00.00001Z';
  for (const { content, evidence } of records(other)) {
    evidence.acquired_at = '2026-12-16T09:00:00.000010+09:00';
    for (const period of [content.period, evidence.period].filter(Boolean)) {
      period.start_at = period.start_at.replace('+09:00', '.000000+09:00');
    }
  }
  const work = () => ({ ...current, drafts: [saved(other)] });
  await read(work());
  other.unit_cost.cost.evidence.acquired_at = '2026-12-16T00:00:00.000011Z';
  await assert.rejects(read(work()), { code: 'unavailable' });

  const old = legacy();
  for (const { content, evidence } of old.sources) {
    for (const period of [content.period, evidence.period]) {
      period.time_zone = '+00:00';
      for (const key of ['start_at', 'end_at']) period[key] = new Date(period[key]).toISOString();
    }
  }
  await read(old);
  await assert.rejects(read({ ...legacy(), drafts: [saved(old)] }), { code: 'unavailable' });
});

test('前後期の間隔は空けられる。出典と一致しても比較期間の長さが違えば保存版も最新も開かない', async t => {
  const read = mockRead(t);
  for (const build of [report, legacy]) {
    const data = build();
    const after = data.sources[1];
    const periods = [after.content.period, after.evidence.period];
    if (data.unit_cost) periods.push(data.unit_cost.cost.evidence.period, data.unit_cost.receptions.evidence.period);
    for (const p of periods) {
      p.start_at = '2026-12-10T00:00:00.000001+09:00';
      p.end_at = '2026-12-17T00:00:00.000001+09:00';
    }
    await read(data);
    for (const end of ['2026-12-18T00:00:00.000001+09:00', '2026-12-17T00:00:00+09:00']) {
      for (const p of periods) p.end_at = end;
      await assert.rejects(read(data), { code: 'unavailable' });
      await assert.rejects(read({ ...legacy(9), drafts: [saved(data)] }), { code: 'unavailable' });
    }
  }
});

test('資料は固定時差での年を使い、UTC に直して年境界を越えても開ける', async t => {
  const read = mockRead(t);
  for (const [offset, stamps] of [
    ['+09:00', ['0001-01-01T00:00:00', '0001-01-08T00:00:00', '0001-01-15T00:00:00']],
    ['-09:00', ['9999-12-17T22:00:00', '9999-12-24T22:00:00', '9999-12-31T22:00:00']],
  ]) {
    const current = report();
    for (const [index, { content, evidence }] of current.sources.entries()) {
      content.period = { time_zone: offset, start_at: stamps[index] + offset, end_at: stamps[index + 1] + offset };
      evidence.period = { ...content.period };
    }
    for (const detail of [current.unit_cost.cost, current.unit_cost.receptions]) {
      detail.evidence.period = { ...current.sources[1].content.period };
    }
    assert.deepEqual((await read(current)).latest.unit_cost, current.unit_cost);
    current.sources[0].content.period.start_at = '0000-01-01T00:00:00' + offset;
    await assert.rejects(read(current), { code: 'unavailable' });
  }
});

test('集計の日時も正規化前に検査し、不正な暦日や端数を同一視しない', async t => {
  const read = mockRead(t);
  for (const stamp of ['2026-02-29T00:00:00Z', '2026-03-01T00:00:00.0000001Z', '2026-03-01T00:00:00-00:00']) {
    for (const build of [report, legacy]) {
      const data = build();
      data.sources[0].evidence.acquired_at = stamp;
      await assert.rejects(read(data), { code: 'unavailable' });
      data.sources[0].evidence.acquired_at = '2026-03-01T00:00:00Z';
      data.sources[1].evidence.published_at = stamp;
      await assert.rejects(read(data), { code: 'unavailable' });
    }
  }
});

test('集客の最新と保存に単価を混ぜない', async t => {
  const read = mockRead(t);
  const article = fixture('acquisition/article');
  const sources = [{ evidence: evidence(article.source_versions[0], null, '架空の相談メモ'), content: '架空の相談' }];
  const savedArticle = { artifact_id, revision: 1, draft: article, comparison: null,
    cited_sources: [sources[0].evidence], cited_content: [sources[0].content] };
  const work = { operation: 'read_work', scope: { ...scope, purpose: 'acquisition' }, objective: '架空の記事',
    comparison: null, sources, drafts: [savedArticle] };
  await read(work);
  for (const row of [work, work.drafts[0], work.drafts[0].draft]) {
    row.unit_cost = report().unit_cost;
    await assert.rejects(read(work), { code: 'unavailable' });
    delete row.unit_cost;
  }
});

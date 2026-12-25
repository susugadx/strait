import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { changedIdeaFields, buildEstimates, buildInitial, buildPlan, buildResult, dueReevaluations, readIdeas, saveIdeas,
  timeBalance, workPeriods } from '../src/ideas.ts';

const history = JSON.parse(readFileSync(new URL(
  '../../crates/strait-contract/tests/fixtures/exploration/record.json', import.meta.url,
), 'utf8'));
const scope = history.scope;
const empty = { scope, revision: null, record: null };
const saved = { scope, revision: 3, record: history };
const id = n => '00000000-0000-4000-8000-' + String(n).padStart(12, '0');
const token = 'a'.repeat(64);

const initial = history.options.filter(row => row.option.revision === 1).map(row => ({
  name: row.name, proposal: row.proposal, demand_hypothesis: row.demand_hypothesis, ...row.test_plan,
}));
const noFigure = { value: '', unit: '', clear: false };
const figures = {
  start: '2027-01-01T00:00', end: '2027-02-01T00:00', zone: '+09:00', basis: '架空の予約 2 件を想定',
  estimated_cost: { ...noFigure, value: '0', unit: '円' },
  expected_gross_profit: { ...noFigure, value: '-351.25', unit: '円' },
  estimated_work_time: { ...noFigure, value: '2.50', unit: '時間' },
  burden: '月末に在庫確認', clearBurden: false,
};

test('余りと不足は時間から分に直し、小数部と大きな値を丸めない', () => {
  const figure = history.options[0].estimated_work_time;
  const balance = (value, unit, minutes) => timeBalance({ ...figure, value, unit }, figure.period, minutes);
  assert.equal(balance('2.50', '時間', '150'), 'ちょうど');
  assert.equal(balance('0', '分', '0'), 'ちょうど');
  assert.equal(balance('0.01', '時間', '1'), '余り 0.4 分');
  assert.equal(balance('1.00000000000000001', '時間', '60'), '不足 0.0000000000000006 分');
  assert.equal(balance('9007199254740993', '分', '9007199254740992'), '不足 1 分');
  const long = '1.' + '0'.repeat(1019) + '1';
  assert.equal(balance(long, '時間', '60'), '不足 0.' + '0'.repeat(1018) + '6 分');
  assert.match(balance(long + '0', '時間', '60'), /計算上限/);
  assert.match(balance('1', '分', '9'.repeat(1024)), /計算上限/);
  assert.equal(balance('2', '分', ''), '使える時間が未入力です');
  for (const bad of ['-1', '0.1', '1e3', ' ']) assert.match(balance('2', '分', bad), /整数/);
  for (const unit of ['日', '時間／週', '人分']) assert.match(balance('2', unit, '120'), /比較保留/);
});

test('開始、終了、時差が一致する期間だけをまとめ、未試算と別期間の比較を保留する', () => {
  const row = history.options[0];
  const estimate = row.estimated_work_time;
  const period = estimate.period;
  const same = { ...period, start_at: '2026-12-01T00:00:00.000+09:00' };
  const later = { ...period, end_at: '2027-01-01T00:00:00.000001+09:00' };
  const earlier = { ...period, start_at: '2026-11-30T00:00:00+09:00' };
  const utc = { start_at: '2026-11-30T15:00:00Z', end_at: '2026-12-31T15:00:00Z', time_zone: '+00:00' };
  const trial = window => ({ ...row, estimated_work_time: { ...estimate, period: window } });
  assert.deepEqual(workPeriods([row, trial(same), trial(later), trial(earlier), trial(utc)]), [period, later, earlier, utc]);
  assert.equal(timeBalance(estimate, same, '0'), '不足 270 分');
  for (const other of [later, earlier, utc]) assert.match(timeBalance(estimate, other, '270'), /対象期間が異なります/);
  assert.match(timeBalance(null, period, '0'), /未試算/);
});

test('同名の別案や新旧逆の比較を行わず、出典の順序と版の違いを区別する', () => {
  const [first, later, other] = history.options;
  assert.equal(first.name, other.name);
  assert.equal(changedIdeaFields(other, later), undefined);
  assert.equal(changedIdeaFields(later, first), undefined);
  assert.equal(changedIdeaFields(first, first), undefined);

  const refs = [1, 2].map(n => ({ source_id: id(n), revision: 1 }));
  const prior = { ...first, source_versions: refs };
  const copy = { ...prior, option: later.option, source_versions: [...refs].reverse() };
  assert.deepEqual(changedIdeaFields(prior, copy), []);
  const correction = [{ ...refs[0], revision: 2 }, refs[1]];
  assert.deepEqual(changedIdeaFields(prior, { ...copy, source_versions: correction }), ['proposal']);
  const finding = { ...prior.complaints, source_versions: correction };
  assert.deepEqual(changedIdeaFields(prior, { ...copy, complaints: finding }), ['complaints']);
  assert.deepEqual(changedIdeaFields(prior, { ...copy, willingness_to_pay: finding }), ['willingness_to_pay']);
  assert.deepEqual(changedIdeaFields(prior, { ...copy, test_plan: { method: '架空例', criteria: '期間内に2件' } }),
    ['test_plan']);
});

test('試算値が同じでも根拠、単位、期間、未試算への変化を見せる', () => {
  const savedOption = buildEstimates(saved, history.options[1].option, figures).record.options.at(-1);
  const prior = structuredClone(savedOption);
  const revision = { ...prior.option, revision: prior.option.revision + 1 };
  const cost = prior.estimated_cost;
  for (const updated of [null, { ...cost, basis: '別の在庫を使う' }, { ...cost, unit: '千円' },
    { ...cost, period: { ...cost.period, end_at: '2027-03-01T00:00:00+09:00' } }]) {
    assert.deepEqual(changedIdeaFields(savedOption, { ...prior, option: revision, estimated_cost: updated }),
      ['estimated_cost']);
  }
  assert.deepEqual(savedOption, prior);
});

test('試算を案の新版へ保存し、元の案・計画・観測・判断は変えない', () => {
  const original = structuredClone(history);
  const row = history.options[1];
  const update = buildEstimates(saved, row.option, figures);
  assert.notEqual(typeof update, 'string');
  assert.deepEqual(history, original);
  const period = { start_at: '2027-01-01T00:00:00+09:00', end_at: '2027-02-01T00:00:00+09:00', time_zone: '+09:00' };
  const amount = (value, unit) => ({ value, unit, period, basis: figures.basis });
  const next = {
    ...row, option: { ...row.option, revision: row.option.revision + 1 },
    estimated_cost: amount('0', '円'), expected_gross_profit: amount('-351.25', '円'),
    estimated_work_time: amount('2.50', '時間'), recurring_burden: figures.burden,
  };
  assert.deepEqual(update.record, { ...original, options: [...original.options, next] });
  const work = { ...saved, record: update.record };
  assert.equal(typeof buildEstimates(work, row.option, figures), 'string');
  assert.equal(typeof buildEstimates(work, next.option, figures), 'string');
  const cleared = buildEstimates(work, next.option, {
    start: '', end: '', zone: '', basis: '', estimated_cost: noFigure, estimated_work_time: noFigure,
    expected_gross_profit: { ...noFigure, clear: true }, burden: '', clearBurden: true,
  });
  assert.deepEqual(cleared.record.options.at(-1), {
    ...next, option: { ...next.option, revision: next.option.revision + 1 },
    expected_gross_profit: null, recurring_burden: null,
  });
});

test('試算は値と単位、期間、根拠を一緒に照合し未入力を実測ゼロにしない', () => {
  const start = buildInitial(empty, history.question, initial);
  const work = { scope, record: start.record, revision: 1 };
  const target = start.record.options[0].option;
  for (const patch of [
    { zone: '-00:00' }, { start: figures.end }, { start: '2027-02-30T01:00' }, { basis: '　' },
    { estimated_cost: { ...noFigure, unit: '円' } }, { estimated_work_time: { ...noFigure, value: '3' } },
    { estimated_cost: { ...figures.estimated_cost, clear: true } },
    { estimated_work_time: { ...figures.estimated_work_time, value: '-4.5' } },
    { estimated_cost: { ...figures.estimated_cost, value: '1e4' } }, { clearBurden: true },
    { estimated_cost: noFigure, estimated_work_time: noFigure, expected_gross_profit: noFigure },
  ]) assert.equal(typeof buildEstimates(work, target, { ...figures, ...patch }), 'string');
  const update = buildEstimates(work, target, { ...figures, estimated_cost: noFigure, expected_gross_profit: noFigure });
  assert.equal(update.record.options.at(-1).estimated_cost, null);
  assert.equal(update.record.options.at(-1).estimated_work_time.value, '2.50');
  assert.equal(update.record.options[1].estimated_work_time, null);
  assert.equal(typeof buildEstimates(empty, target, figures), 'string');
});

const resultInput = {
  start: '2026-12-21T09:00', end: '2026-12-22T09:00', zone: '+09:00',
  observed: '架空試験の希望者は0人だった。', decision: 'decline', reason: '続けるための基準を満たさなかった。',
  decided: '2026-12-22T10:00', reevaluate: '2027-01-09T10:00',
};

test('探索以外の目的や保存対象と異なる案は要求を送る前に拒否する', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => { throw new Error('送信禁止'); });
  const request = buildInitial(empty, history.question, initial);
  assert.notEqual(typeof request, 'string');
  const other = { ...scope, purpose: 'acquisition' };
  await assert.rejects(readIdeas(token, other), { code: 'unavailable' });
  await assert.rejects(saveIdeas(token, { ...request, scope: other }, 1), { code: 'unavailable' });
  const record = { ...request.record, scope: { ...scope, work_id: id(91) } };
  await assert.rejects(saveIdeas(token, { ...request, record }, 1), { code: 'unavailable' });
  assert.equal(fetch.mock.calls.length, 0);
});

function readResponse(work) {
  return { operation: 'read_work', ...work };
}
function ok(result) {
  return Response.json({ status: 'ok', result });
}

test('未保存を読み、同名の仮説2案を未確認のまま別IDと試験計画付きで作成する', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => ok(readResponse(empty)));
  const ids = [id(1), id(2), id(3)];
  const random = t.mock.method(crypto, 'randomUUID', () => ids.shift());
  const work = await readIdeas(token, scope);
  assert.deepEqual(work, empty);
  assert.equal(random.mock.callCount(), 0);
  assert.deepEqual(JSON.parse(fetch.mock.calls[0].arguments[1].body), { operation: 'read_work', scope });

  const request = buildInitial(work, history.question, initial);
  assert.equal(request.operation, 'save_draft');
  assert.equal(request.request_id, id(3));
  assert.deepEqual(request.record.options.map(row => row.option), [
    { option_id: id(1), revision: 1 }, { option_id: id(2), revision: 1 },
  ]);
  assert.equal(request.record.options[0].name, request.record.options[1].name);
  for (const row of request.record.options) {
    assert.deepEqual(row.complaints, { state: 'unchecked' });
    assert.deepEqual(row.willingness_to_pay, { state: 'unchecked' });
    assert.deepEqual(row.source_versions, []);
    assert.equal(row.estimated_cost, null);
    assert.ok(row.test_plan.method);
    assert.ok(row.test_plan.criteria);
  }
  assert.deepEqual(request.record.sources, []);
  assert.deepEqual(request.record.results, []);
});

test('同名の仮説2案を計画なしで保存し、案ごとに後から計画の版を追加する', async t => {
  const noPlan = { method: '', criteria: '\t\u0085\u3000' };
  const request = buildInitial(empty, history.question, initial.map(input => ({ ...input, ...noPlan })));
  const [first, second] = request.record.options;
  assert.equal(first.name, second.name);
  assert.notEqual(first.option.option_id, second.option.option_id);
  assert.deepEqual(request.record.options.map(row => row.test_plan), [null, null]);

  let reopened = { scope, revision: 1, record: request.record };
  t.mock.method(globalThis, 'fetch', async () => ok(readResponse(reopened)));
  for (const [index, row] of request.record.options.entries()) {
    const { method, criteria } = initial[index];
    const work = await readIdeas(token, scope);
    assert.equal(typeof buildResult(work, row.option, resultInput), 'string');
    assert.equal(typeof buildPlan(work, row.option, { method, criteria: '' }), 'string');
    const update = buildPlan(work, row.option, { method, criteria });
    const next = { ...row.option, revision: 2 };
    assert.deepEqual(update.record, { ...work.record, options: [
      ...work.record.options, { ...row, option: next, test_plan: { method, criteria } },
    ] });
    reopened = { scope, revision: work.revision + 1, record: update.record };
    const savedPlan = await readIdeas(token, scope);
    assert.equal(typeof buildResult(savedPlan, row.option, resultInput), 'string');
    assert.deepEqual(buildResult(savedPlan, next, resultInput).record.results[0].option, next);
  }
});

test('初回は案ごとに計画の有無を選べ、記入した両欄はそのまま保存する', () => {
  const [first, second] = initial;
  const noPlan = { method: ' \n', criteria: '' };
  const method = '　' + second.method + '\n';
  const criteria = second.criteria;
  const mixed = buildInitial(empty, history.question, [{ ...first, ...noPlan }, { ...second, method }]);
  assert.deepEqual(mixed.record.options.map(row => row.test_plan), [null, { method, criteria }]);

  const reverse = buildInitial(empty, history.question, [{ ...second, method }, { ...first, ...noPlan }]);
  assert.deepEqual(reverse.record.options.map(row => row.test_plan), [{ method, criteria }, null]);
});

test('初回の片欄だけの入力や無効な文字を空欄扱いせず、要求を発行しない', t => {
  const random = t.mock.method(crypto, 'randomUUID', () => id(7));
  for (const [index, change] of [
    [0, { method: '', criteria: '1名以上' }],
    [1, { method: '試しに聞く', criteria: '\u0085\u3000' }],
    [1, { method: '\0', criteria: '' }],
  ]) {
    const input = initial.map((row, position) => position === index ? { ...row, ...change } : row);
    assert.equal(buildInitial(empty, history.question, input), `案 ${index + 1} の試験方法と判定基準を入力してください。`);
  }
  assert.equal(random.mock.callCount(), 0);
});

test('同名案、訂正前の出典、異なる時点、未確認と実測0を持つ履歴を保持する', async t => {
  t.mock.method(globalThis, 'fetch', async () => ok(readResponse(saved)));
  const work = await readIdeas(token, scope);
  assert.deepEqual(work, saved);
  const [old, corrected, rental] = work.record.options;
  assert.equal(old.name, rental.name);
  assert.equal(old.complaints.state, 'observed');
  assert.equal(old.willingness_to_pay.state, 'unchecked');
  assert.match(rental.willingness_to_pay.detail, /0名/);
  assert.equal(old.estimated_work_time.value, '4.5');
  assert.equal(corrected.estimated_work_time, null);
  assert.equal(rental.expected_gross_profit.value, '-2000');
  for (const [index, option] of [old, corrected].entries()) {
    const source = work.record.sources[index];
    assert.deepEqual(option.complaints.source_versions[0], source.evidence.source);
    assert.notEqual(source.observed_at, source.evidence.acquired_at);
    assert.ok(source.region);
  }
});

test('見直し日時を迎えた判断だけを残し、同名の案と判断時の旧版を区別する', async t => {
  const [old, corrected, other] = history.options;
  assert.equal(old.name, other.name);
  const earlier = { ...history.results[0], reevaluate_at: '2026-12-21T10:00:00.001999+09:00' };
  const equal = { ...history.results[1], reevaluate_at: '2026-12-20T20:00:00.002000-05:00' };
  const later = {
    ...earlier, result_id: id(21), option: corrected.option, decided_at: '2026-12-09T11:00:00+09:00',
    reevaluate_at: '2026-12-21T01:00:00.002001Z',
  };
  const work = { ...saved, record: { ...history, results: [earlier, equal, later] } };
  t.mock.method(globalThis, 'fetch', async () => ok(readResponse(work)));
  const { record } = await readIdeas(token, scope);

  const firstDue = { option: old, result: earlier };
  const secondDue = { option: other, result: equal };
  assert.deepEqual(dueReevaluations(record, '2026-12-21T01:00:00.001998Z'), []);
  assert.deepEqual(dueReevaluations(record, '2026-12-21T01:00:00.001999Z'), [firstDue]);
  assert.deepEqual(dueReevaluations(record, '2026-12-21T01:00:00.002Z'), [firstDue, secondDue]);
  assert.deepEqual(dueReevaluations(record, '2026-12-21T01:00:00.002001Z'), [
    firstDue, secondDue, { option: corrected, result: later },
  ]);
});

test('判断した時点で取得・観測済みの出典版だけを使い、後日の別版への訂正は妨げない', () => {
  const [old, corrected] = history.options;
  const at = {
    ...resultInput, start: '2026-12-01T00:00', end: '2026-12-02T00:00',
    zone: '+00:00', decided: '2026-12-04T03:00',
  };
  assert.ok(buildResult(saved, corrected.option, at).record);
  const early = { ...at, decided: '2026-12-04T02:59:59.999999' };
  assert.match(buildResult(saved, corrected.option, early), /判断日時までに取得/);
  assert.ok(buildResult(saved, old.option, early).record);
});

test('別事業と別仕事の応答、版や資料が欠けた応答、閲覧拒否を未保存に置き換えない', async t => {
  let response;
  t.mock.method(globalThis, 'fetch', async () => response);
  for (const value of [
    { ...empty, revision: 1 },
    { ...saved, scope: { ...scope, business_id: id(77) } },
    { ...saved, record: { ...history, scope: { ...scope, work_id: id(78) } } },
    { ...saved, record: { ...history, sources: history.sources.slice(1) } },
    { ...saved, record: { ...history, results: [
      { ...history.results[0], source_versions: [history.sources[1].evidence.source] }, history.results[1],
    ] } },
    { ...saved, record: { ...history, results: [
      { ...history.results[0], option: history.options[1].option }, history.results[1],
    ] } },
    { ...saved, record: { ...history, sources: [
      { ...history.sources[0], observed_at: '2026-12-03T01:00:00.000001Z' }, ...history.sources.slice(1),
    ] } },
    { ...saved, record: { ...history, options: [
      { ...history.options[0], estimated_work_time: { ...history.options[0].estimated_work_time, value: '-4.5' } },
      ...history.options.slice(1),
    ] } },
    { ...saved, record: { ...history, options: history.options.slice(1) } },
    { ...saved, record: { ...history, results: [
      { ...history.results[0], option: { ...history.results[0].option, revision: 3 } },
    ] } },
  ]) {
    response = ok(readResponse(value));
    await assert.rejects(readIdeas(token, scope), { code: 'unavailable' });
  }
  response = Response.json({ status: 'error', code: 'denied' }, { status: 403 });
  await assert.rejects(readIdeas(token, scope), { code: 'denied' });
});

test('旧版の計画に結果を追記し、他の版、資料、見積、既存結果を変更しない', t => {
  const ids = [id(4), id(5)];
  const random = t.mock.method(crypto, 'randomUUID', () => ids.shift());
  const old = history.options[0];
  const request = buildResult(saved, old.option, resultInput);
  assert.equal(random.mock.callCount(), 2);
  assert.deepEqual(request, {
    operation: 'save_draft', scope, request_id: id(5),
    record: {
      ...history,
      results: [...history.results, {
        result_id: id(4), option: old.option, observed: resultInput.observed,
        period: {
          start_at: '2026-12-21T09:00:00+09:00', end_at: '2026-12-22T09:00:00+09:00', time_zone: '+09:00',
        },
        source_versions: [], decision: 'decline', reason: resultInput.reason,
        decided_at: '2026-12-22T10:00:00+09:00', reevaluate_at: '2027-01-09T10:00:00+09:00',
      }],
    },
  });
});

test('計画なしの最新案にだけ次の版を作り、その時点の見積と引用を複製する', () => {
  const [old, corrected, other] = history.options;
  const unplanned = { ...other, test_plan: null };
  const record = { ...history, options: [old, corrected, unplanned], results: [history.results[0]] };
  const work = { ...saved, record };
  const plan = { method: '架空の利用者5名に条件を示す。', criteria: '2名以上が提示条件を選ぶ。' };
  assert.equal(typeof buildPlan(work, old.option, plan), 'string');
  assert.equal(typeof buildResult(work, unplanned.option, resultInput), 'string');
  const request = buildPlan(work, unplanned.option, plan);
  assert.deepEqual(request.record, { ...record, options: [...record.options, {
    ...unplanned, option: { ...unplanned.option, revision: 2 }, test_plan: plan,
  }] });
});

test('必須入力、時差、時系列と選択した版を検査し、入力が成立する前に要求IDを発行しない', t => {
  const random = t.mock.method(crypto, 'randomUUID', () => id(6));
  const selected = history.options[0].option;
  for (const change of [
    { observed: '' }, { reason: '\u3000' }, { decision: 'pending' }, { zone: '-00:00' },
    { start: '2026-02-30T09:00' }, { end: resultInput.start }, { decided: resultInput.start },
    { reevaluate: resultInput.end },
  ]) {
    assert.equal(typeof buildResult(saved, selected, { ...resultInput, ...change }), 'string');
  }
  assert.equal(typeof buildResult(saved, { ...selected, revision: 3 }, resultInput), 'string');
  assert.equal(typeof buildInitial(empty, '', initial), 'string');
  assert.equal(typeof buildInitial(saved, history.question, initial), 'string');
  assert.equal(random.mock.callCount(), 0);
});

test('保存応答が失われた要求を同じ内容で送れ、異なる受付や保存版を成功としない', async t => {
  const request = buildResult(saved, history.options[0].option, resultInput);
  const receipt = { operation: 'save_draft', scope, request_id: request.request_id, revision: 4 };
  let reply;
  const fetch = t.mock.method(globalThis, 'fetch', async () => {
    if (!reply) throw new TypeError('模擬応答消失');
    return ok(reply);
  });
  await assert.rejects(saveIdeas(token, request, 4), TypeError);
  reply = receipt;
  assert.equal(await saveIdeas(token, request, 4), 4);
  const [[firstPath, firstRequest], [retryPath, retryRequest]] = fetch.mock.calls.map(call => call.arguments);
  assert.equal(firstPath, '/api/work');
  assert.equal(retryPath, firstPath);
  assert.equal(firstRequest.body, retryRequest.body);
  assert.deepEqual(JSON.parse(retryRequest.body), request);
  for (const change of [{ revision: 5 }, { request_id: id(90) }, { scope: { ...scope, work_id: id(91) } }]) {
    reply = { ...receipt, ...change };
    await assert.rejects(saveIdeas(token, request, 4), { code: 'unavailable' });
  }
});

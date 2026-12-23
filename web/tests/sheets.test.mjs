import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { readContext, readWork, saveDraft } from '../src/api.ts';
import { isDue, lastAction } from '../src/actions.ts';
import { buildDraft, countLabel, editorKey, resolveSheet, sourceRefs, versionRef } from '../src/sheet.ts';

function fixture(name) {
  return JSON.parse(readFileSync(new URL(`../../crates/strait-contract/tests/fixtures/${name}.json`, import.meta.url), 'utf8'));
}

const base = fixture('read_work.response').result;
const acquisition = { ...base.scope, purpose: 'acquisition' };
const operations = { ...base.scope, purpose: 'client_operations' };
const article = fixture('acquisition/article');
const social = fixture('acquisition/social');
const site = fixture('acquisition/site');
const report = fixture('report/draft');
const articleId = social.article;
const other = { artifact_id: '00000000-0000-4000-8000-000000000099', revision: 1 };
const both = { events: 'decreased', receptions: 'decreased', assessment: 'both_decreased_cause_unknown' };
const token = 'd3'.repeat(32);

function evidence(source, period = null) {
  return { ...base.candidates[0].evidence[0], source, period };
}

function work(scope, sources, drafts = [], comparison = null) {
  return { operation: 'read_work', scope, objective: '架空の相談', sources, drafts, comparison };
}

function saved(id, draft, sources, comparison = null) {
  return { ...id, draft, cited_sources: sources.map(item => item.evidence), cited_content: sources.map(item => item.content), comparison };
}

function memo(revision) {
  return [{ evidence: evidence({ ...article.source_versions[0], revision }), content: '相談メモ ' + revision }];
}

function observations(file, revision = 1) {
  const before = fixture('report/before');
  const after = fixture('report/' + file);
  return [
    { evidence: evidence(report.before, before.period), content: before },
    { evidence: evidence({ ...report.after, revision }, after.period), content: after },
  ];
}

function mockRead(t, result) {
  const requests = [];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    const body = JSON.parse(options.body);
    requests.push({ url, body });
    return Response.json(url === '/api/context' ? { scope: result.scope } : { status: 'ok', result });
  });
  return requests;
}

test('新規記事とSNS原稿・サイト修正案で本文、指標、保存した記事版とメモを分ける', async t => {
  const result = work(acquisition, memo(2), [
    saved(articleId, article, memo(1)),
    saved({ ...articleId, revision: 2 }, { ...article, headline: '新しい見出し' }, memo(1)),
  ]);
  const requests = mockRead(t, result);
  const sheet = await readWork(token, (await readContext(token)).scope);
  assert.deepEqual(requests, [
    { url: '/api/context', body: {} }, { url: '/api/work', body: { operation: 'read_work', scope: acquisition } },
  ]);
  const latest = { refs: sourceRefs(sheet.latest), text: article };
  assert.deepEqual(buildDraft(resolveSheet(sheet, 'new', latest), latest), { ...article, source_versions: latest.refs });
  for (const draft of [social, site]) {
    const choice = { kind: draft.kind, article: articleId };
    const selected = resolveSheet(sheet, choice);
    assert.equal(selected.article.draft.headline, article.headline);
    assert.deepEqual(selected.references.content, ['相談メモ 1']);
    assert.deepEqual(buildDraft(selected, { text: draft }), draft);
    assert.notEqual(editorKey(choice), editorKey({ ...choice, article: { ...articleId, revision: 2 } }));
    assert.equal(buildDraft(selected, { text: { ...draft, metric: '　' } }), undefined);
  }
  assert.notEqual(editorKey(social), editorKey(site));
});

test('初稿前の訂正でも、旧版だけ・新旧両順を選べる。別の原稿から不足分を補わない', async t => {
  const current = memo(2);
  const result = { ...work(acquisition, current), previous_sources: memo(1) };
  mockRead(t, result);
  const workNow = await readWork(token, acquisition);
  const old = article.source_versions[0];
  const latest = current[0].evidence.source;
  for (const refs of [[old], [old, latest], [latest, old]]) {
    const edit = { refs, text: article };
    const selected = resolveSheet(workNow, 'new', edit);
    assert.deepEqual(selected.references.content, refs.map(ref => '相談メモ ' + ref.revision));
    assert.deepEqual(buildDraft(selected, edit).source_versions, refs);
  }
  assert.equal(resolveSheet(workNow, 'new', { refs: [old, old] }).references, undefined);
  result.previous_sources = [];
  result.drafts = [saved(articleId, article, memo(1))];
  const reloaded = await readWork(token, acquisition);
  assert.equal(resolveSheet(reloaded, 'new', { refs: [old] }).references, undefined);
  assert.equal(resolveSheet(reloaded, 'new', { refs: [old, latest] }).references, undefined);
  assert.deepEqual(resolveSheet(reloaded, articleId).references.content, ['相談メモ 1']);
  for (const bad of [memo(2), memo(3), [...memo(1), ...memo(1)]]) {
    result.previous_sources = bad;
    await assert.rejects(readWork(token, acquisition), { code: 'unavailable' });
  }
});

test('資料の訂正後も派生原稿の改訂で元記事の版を固定し、引用するメモだけ明示変更できる', async t => {
  const result = work(acquisition, memo(2), [saved(other, social, memo(1)), saved(articleId, article, memo(1))]);
  mockRead(t, result);
  const sheet = await readWork(token, acquisition);
  assert.deepEqual(buildDraft(resolveSheet(sheet, other)), social);
  const edit = { refs: sourceRefs(sheet.latest), text: { body: '編集した投稿' } };
  const changed = buildDraft(resolveSheet(sheet, other, edit), edit);
  assert.deepEqual(changed, { ...social, body: edit.text.body, source_versions: edit.refs });
  assert.deepEqual(versionRef(sheet.drafts[1]), articleId);
  assert.deepEqual(buildDraft(resolveSheet(sheet, other)), social);
});

test('未保存の入力が参照した資料が再読込で消えたら、別のメモに自動で差し替えない', async t => {
  const result = work(acquisition, memo(2));
  mockRead(t, result);
  const sheet = await readWork(token, acquisition);
  const edit = { refs: article.source_versions, text: article };
  const stale = resolveSheet(sheet, 'new', edit);
  assert.equal(stale.references, undefined);
  assert.equal(buildDraft(stale, edit), undefined);
  assert.equal(buildDraft(resolveSheet(sheet, other), edit), undefined);
});

test('顧客向け報告は当時の受付4件を維持し、訂正後の5件に切り替えると後期だけ版2になる', async t => {
  const result = work(operations, observations('corrected', 2), [saved(other, report, observations('after'), both)], both);
  mockRead(t, result);
  const sheet = await readWork(token, (await readContext(token)).scope);
  const original = resolveSheet(sheet, other);
  assert.equal(countLabel(original.references.content[1].receptions), '4 件');
  assert.deepEqual(buildDraft(original), report);
  const edit = { refs: sourceRefs(sheet.latest), text: { next_steps: '追加で確認' } };
  const changed = resolveSheet(sheet, other, edit);
  assert.equal(countLabel(changed.references.content[1].receptions), '5 件');
  assert.deepEqual(buildDraft(changed, edit), { ...report, next_steps: edit.text.next_steps, after: { ...report.after, revision: 2 } });
  assert.deepEqual(buildDraft(original), report);
});

test('実測の0件、未取得、上限の件数を混同せず、サーバーによる判定を保持する', async t => {
  const result = work(operations, observations('zero'), [], both);
  mockRead(t, result);
  for (const [file, expected, comparison] of [
    ['zero', '0 件', both],
    ['steady_receptions', '8 件', { ...both, receptions: 'unchanged', assessment: 'check_measurement' }],
    ['unchanged', '8 件', { events: 'unchanged', receptions: 'unchanged', assessment: 'unchanged' }],
    ['unavailable', '未取得', { ...both, receptions: 'unknown', assessment: 'pending' }],
  ]) {
    result.sources = observations(file);
    result.comparison = comparison;
    const sheet = await readWork(token, operations);
    assert.equal(countLabel(sheet.latest.content[1].receptions), expected);
    assert.deepEqual(sheet.latest.comparison, comparison);
  }
  assert.equal(countLabel({ state: 'measured', value: '18446744073709551615' }), '18446744073709551615 件');
});

test('別目的、引用順の誤り、元記事の欠落、判定や取得状態の不備は本文を渡さず拒否する', async t => {
  const result = work(acquisition, memo(1), [saved(other, social, memo(1))]);
  mockRead(t, result);
  const reject = scope => assert.rejects(readWork(token, scope), { code: 'unavailable' });
  await reject(acquisition);
  result.drafts.push(saved(articleId, article, memo(1)));
  await reject(operations);
  await readWork(token, acquisition);
  result.drafts[0].cited_content = [];
  await reject(acquisition);
  const current = observations('after');
  Object.assign(result, work(operations, current, [saved(other, report, [...current].reverse(), both)], both));
  await reject(operations);
  result.drafts = [];
  result.comparison = { ...both, assessment: '非公開のエラー' };
  await reject(operations);
  result.comparison = both;
  current[1].content.receptions = { state: 'not_acquired', value: '0' };
  await reject(operations);
  current[1].content.receptions = { state: 'measured', value: '18446744073709551616' };
  await reject(operations);
  result.scope = { ...operations, purpose: 'unknown' };
  await assert.rejects(readContext(token), { code: 'unavailable' });
});

test('探索の仕事は開けるが、三業務の本文の読取・保存には渡さない', async t => {
  const scope = { ...operations, purpose: 'exploration' };
  const requests = mockRead(t, { scope });
  assert.deepEqual(await readContext(token), { scope, researchDemo: false });
  await assert.rejects(readWork(token, scope), { code: 'unavailable' });
  await assert.rejects(saveDraft(token, { operation: 'save_draft', scope }), { code: 'unavailable' });
  assert.deepEqual(requests, [{ url: '/api/context', body: {} }]);
});

test('保存結果の仕事と目的を照合し、権限拒否時の詳細を出さない', async t => {
  const request = { operation: 'save_draft', scope: operations, target: { mode: 'create' }, request_id: other.artifact_id, draft: report };
  const result = { ...other, operation: request.operation, request_id: request.request_id, scope: acquisition };
  const replies = [
    { status: 'ok', result },
    { status: 'error', code: 'denied', message: '架空の機密情報' },
    { status: 'ok', result: { ...result, scope: operations } },
  ];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, '/api/work');
    assert.deepEqual(JSON.parse(options.body), request);
    return Response.json(replies.shift());
  });
  await assert.rejects(saveDraft(token, request), { code: 'unavailable' });
  await assert.rejects(saveDraft(token, request), { code: 'denied', message: 'denied' });
  assert.deepEqual(await saveDraft(token, request), other);
});

const hold = {
  ...articleId, action_id: '00000000-0000-4000-8000-000000000071', disposition: 'deferred', note: '確認待ち',
  recorded_at: '2026-12-20T00:00:00.123456Z', performed_at: null, review_at: '2026-12-20T09:00:00+09:00', implementation_id: null,
};
const done = {
  ...hold, disposition: 'accepted', note: '手動で実施', implementation_id: '00000000-0000-4000-8000-000000000081',
  performed_at: '2026-12-20T00:00:00.123455Z', review_at: '2026-12-27T00:00:00Z',
};
const skipped = { ...hold, disposition: 'rejected', note: '見送り', review_at: null };

test('旧応答では施策の追記不可。権限と履歴の片方だけ、または型が異なる応答を拒否', async t => {
  const result = work(operations, observations('after'), [saved(other, report, observations('after'), both)], both);
  mockRead(t, result);
  const old = await readWork(token, operations);
  assert.equal(old.canRecordAction, false);
  assert.deepEqual(old.drafts[0].actions, []);
  const denied = () => assert.rejects(readWork(token, operations), { code: 'unavailable' });
  result.can_record_action = true;
  await denied();
  delete result.can_record_action;
  result.actions = [{ ...hold, ...other }];
  await denied();
  result.can_record_action = 'true';
  await denied();
  result.can_record_action = false;
  const view = await readWork(token, operations);
  assert.equal(view.canRecordAction, false);
  assert.deepEqual(view.drafts[0].actions, [result.actions]);
  result.actions = null;
  await denied();
});

test('施策と結果の追記許可を分け、旧版や履歴の片落ちで結果の入力を許可しない', async t => {
  const result = { ...work(acquisition, memo(1)), can_record_action: true, actions: [] };
  mockRead(t, result);
  const read = () => readWork(token, acquisition);
  const legacy = await read();
  assert.deepEqual(legacy.outcomes, []);
  assert.equal(legacy.canRecordOutcome, false);

  result.can_record_outcome = true;
  await assert.rejects(read(), { code: 'unavailable' });
  delete result.can_record_outcome;
  result.outcomes = [];
  await assert.rejects(read(), { code: 'unavailable' });
  result.can_record_outcome = 'true';
  await assert.rejects(read(), { code: 'unavailable' });
  result.can_record_outcome = true;
  result.can_record_action = false;
  const current = await read();
  assert.equal(current.canRecordAction, false);
  assert.equal(current.canRecordOutcome, true);
  delete result.actions;
  delete result.can_record_action;
  await assert.rejects(read(), { code: 'unavailable' });
});

test('同一時刻でも受付順で施策をまとめ、版ごとに最新の判断の期日だけを判定', async t => {
  const second = { ...articleId, revision: 2 };
  const drafts = [articleId, second, other].map(id => saved(id, article, memo(1)));
  const another = { ...hold, action_id: crypto.randomUUID() };
  const later = { ...skipped, ...second, action_id: crypto.randomUUID() };
  const result = {
    ...work(acquisition, memo(1), drafts), can_record_action: true,
    actions: [hold, another, later, done],
  };
  mockRead(t, result);
  const sheet = await readWork(token, acquisition);
  assert.equal(sheet.canRecordAction, true);
  const [first, revised, separate] = sheet.drafts;
  assert.deepEqual(first.actions, [[hold, done], [another]]);
  assert.deepEqual(revised.actions, [[later]]);
  assert.deepEqual(separate.actions, []);
  assert.deepEqual(lastAction(first.actions[0]), done);
  const now = Date.parse(hold.review_at);
  assert.equal(isDue(first.actions[0], now), false);
  assert.equal(isDue(first.actions[0], Date.parse(done.review_at)), true);
  assert.equal(isDue(first.actions[1], now - 1), false);
  assert.equal(isDue(first.actions[1], now), true);
  assert.equal(isDue(revised.actions[0], now), false);
});

test('存在しない版、施策の版違い、終端後の追記、判断と時刻の不整合を読取で拒否', async t => {
  const drafts = [articleId, other].map(id => saved(id, article, memo(1)));
  const result = { ...work(acquisition, memo(1), drafts), can_record_action: true, actions: [hold, skipped] };
  mockRead(t, result);
  assert.deepEqual((await readWork(token, acquisition)).drafts[0].actions, [[hold, skipped]]);
  for (const events of [
    [hold, { ...done, ...other }], [hold, hold], [done, hold], [skipped, done], [hold, skipped, done],
    [{ ...hold, revision: 2 }], [{ ...hold, action_id: 'unknown' }], [{ ...hold, disposition: 'other' }],
    [{ ...hold, extra: '架空の非公開値' }], [{ ...hold, note: '　' }], [{ ...hold, review_at: '2026-02-29T00:00:00Z' }],
    [{ ...hold, review_at: '2026-01-01T00:00:00.0000001Z' }], [{ ...hold, review_at: '2026-01-01T00:00:00-00:00' }],
    [{ ...hold, review_at: '2026-01-01T00:00:00+14:01' }], [{ ...hold, review_at: '0000-01-01T00:00:00Z' }],
    [{ ...hold, review_at: '0001-01-01T00:00:00+09:00' }], [{ ...hold, review_at: '9999-12-31T23:59:59-01:00' }],
    [{ ...hold, review_at: null }], [{ ...hold, performed_at: done.performed_at }], [{ ...done, implementation_id: null }],
    [{ ...done, performed_at: '2026-12-20T00:00:00.123457Z' }], [{ ...done, review_at: done.performed_at }],
    [{ ...skipped, review_at: hold.review_at }], [{ ...skipped, implementation_id: done.implementation_id }],
  ]) {
    result.actions = events;
    await assert.rejects(readWork(token, acquisition), { code: 'unavailable' });
  }
});

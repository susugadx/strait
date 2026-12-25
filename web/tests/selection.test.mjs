import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readContext } from '../src/api.ts';
import { condition, selection, selectionDetail, selectionPage } from '../src/selection.ts';

const id = n => '00000000-0000-4000-8000-' + n.toString(16).padStart(12, '0');
const token = 'a7'.repeat(32);
const scope = { business_id: id(1), work_id: id(2), purpose: 'sales' };
const view_id = id(3);
const batch_id = id(4);
const first = { candidate_id: id(5), run_id: id(6), source_id: id(7), source_revision: 1, display_name: '同名の架空候補' };
const second = { ...first, candidate_id: id(8), source_id: id(9) };
const save = { operation: 'save_selection', view_id, region: ' 架空市 ', industry: '架空業種' };
const list = { operation: 'selection_members', view_id };
const freeze = { operation: 'freeze_selection', view_id, batch_id, candidate_ids: [second.candidate_id, first.candidate_id] };
const pending = { operation: 'pending_selection', batch_id };
const finish = { operation: 'finish_selection', batch_id, candidate_id: first.candidate_id };
const full = Array.from({ length: 1000 }, (_, i) => ({ ...first, candidate_id: id(i + 1) }));
const reply = result => Response.json({ status: 'ok', result: { scope, ...result } });
const detail = {
  ...first, checked_at: '2024-02-29T12:34:56.123456Z', acquired_at: '2024-02-28T00:00:00Z',
  proposal_basis: '架空の店舗一覧を確認', unverified: ['店舗数', '受付時間'],
};
const latestDetail = { operation: 'selection_detail', view_id, candidate_id: first.candidate_id };
const pendingDetail = { operation: 'pending_detail', batch_id, candidate_id: first.candidate_id };

test('0件、25件境界、101件と上限の一覧を重複・欠落なく表示する', () => {
  const none = new Set();
  assert.deepEqual(selectionPage([], 0, none), {
    index: 0, visible: [], first: 0, last: 0, pages: 0, matched: 0, selected: [], outside: 0,
  });
  for (const [count, pages, remaining] of [[1, 1, 1], [25, 1, 25], [26, 2, 1], [100, 4, 25], [101, 5, 1], [1000, 40, 25]]) {
    const rows = full.slice(0, count);
    const shown = [];
    for (let i = 0; i < pages; i++) {
      const page = selectionPage(rows, i, none);
      assert.equal(page.pages, pages);
      assert.equal(page.matched, count);
      assert.equal(page.first, shown.length + 1);
      assert.equal(page.visible.length, i === pages - 1 ? remaining : 25);
      shown.push(...page.visible);
      assert.equal(page.last, shown.length);
    }
    assert.deepEqual(shown, rows);
  }
});

test('1000件から同名の26件を元の順に絞り込み、候補IDと出典IDでそれぞれを特定する', () => {
  const rows = full.map((row, index) => ({
    ...row, run_id: id(20001), source_id: id(10000 + index),
    display_name: index % 39 === 0 ? 'Sora架空工房' : '架空候補',
  }));
  const namesakes = rows.filter(row => row.display_name === 'Sora架空工房');
  const checked = new Set();
  const firstPage = selectionPage(rows, 0, checked, false, ' sORA架空 ');
  const lastPage = selectionPage(rows, 1, checked, false, ' sORA架空 ');
  assert.equal(namesakes.length, 26);
  assert.deepEqual([firstPage.matched, firstPage.pages, firstPage.first, firstPage.last], [26, 2, 1, 25]);
  assert.deepEqual([lastPage.matched, lastPage.pages, lastPage.first, lastPage.last], [26, 2, 26, 26]);
  assert.deepEqual([...firstPage.visible, ...lastPage.visible], namesakes);
  for (const key of ['candidate_id', 'source_id']) {
    assert.deepEqual(selectionPage(rows, 39, checked, false, namesakes[25][key].toUpperCase()).visible, [namesakes[25]]);
  }
  assert.equal(selectionPage(rows, 0, checked, false, rows[0].run_id).matched, 0);
  assert.equal(selectionPage(rows, 0, checked, false, id(20000)).matched, 0);
  assert.deepEqual(selectionPage(rows, 1, checked, false, '  '), selectionPage(rows, 1, checked));
});

test('同名でも全ページの選択だけが固定対象になり、解除後も最初の要求は変わらない', () => {
  const rows = full.slice(0, 101);
  const checked = new Set([id(1), id(26), id(101)]);
  const original = selectionPage(rows, 1, checked).selected;
  assert.deepEqual(original, [id(1), id(26), id(101)]);
  checked.delete(id(26));
  assert.deepEqual(selectionPage(rows, 0, checked).selected, [id(1), id(101)]);
  assert.deepEqual(selectionPage(rows, 4, checked).selected, [id(1), id(101)]);
  assert.deepEqual(selectionPage(full.slice(101), 0, checked).selected, []);
  assert.deepEqual(original, [id(1), id(26), id(101)]);
});

test('離れたページの同名候補だけを当時の出典付きで並べ、表示切替で固定対象を変えない', () => {
  const rows = full.slice(0, 101);
  rows[100] = { ...rows[100], source_id: id(500), source_revision: 2 };
  const checked = new Set([id(101), id(1)]);
  const review = selectionPage(rows, 0, checked, true);
  assert.deepEqual(review.visible, [rows[0], rows[100]]);
  assert.deepEqual(review.selected, [id(1), id(101)]);
  const all = selectionPage(rows, 4, checked);
  assert.deepEqual(all.visible, [rows[100]]);
  assert.deepEqual(all.selected, review.selected);
  checked.delete(id(1));
  assert.deepEqual(selectionPage(rows, 0, checked, true).visible, [rows[100]]);
});

test('選択中の26件目を外すと前ページに収まり、0件なら表示範囲も消える', () => {
  const rows = full.slice(0, 101);
  const selected = [...rows.slice(0, 25), rows[100]];
  const checked = new Set(selected.map(row => row.candidate_id));
  const review = () => selectionPage(rows, 1, checked, true);
  assert.deepEqual(review(), {
    index: 1, visible: [rows[100]], first: 26, last: 26, pages: 2, matched: 26, selected: [...checked], outside: 0,
  });
  checked.delete(id(101));
  assert.deepEqual(review(), {
    index: 0, visible: rows.slice(0, 25), first: 1, last: 25, pages: 1, matched: 25, selected: [...checked], outside: 0,
  });
  checked.clear();
  assert.deepEqual(review(), { index: 0, visible: [], first: 0, last: 0, pages: 0, matched: 0, selected: [], outside: 0 });
});

test('絞り込みの外や別ページにある選択を分け、選択中の表示でも固定対象を失わない', () => {
  const rows = full.slice(0, 101);
  rows[100] = { ...rows[100], display_name: '別の架空候補' };
  const selected = [id(1), id(26), id(101)];
  const checked = new Set(selected);
  const page = selectionPage(rows, 1, checked, false, '同名');
  assert.deepEqual([page.matched, page.outside, page.visible.length], [100, 1, 25]);
  assert.deepEqual(page.selected, selected);
  const review = () => selectionPage(rows, 0, checked, true, '同名');
  assert.deepEqual(review().visible, [rows[0], rows[25]]);
  assert.equal(review().outside, 1);
  assert.deepEqual(review().selected, selected);
  assert.equal(selectionPage(rows, 0, checked, true, id(10)).matched, 0);
  assert.equal(selectionPage(rows, 0, checked, true, id(10)).outside, 3);
  assert.equal(selectionPage(rows, 0, checked, true).outside, 0);
  checked.delete(id(101));
  assert.equal(review().outside, 0);
  assert.deepEqual(review().selected, selected.slice(0, 2));
});

test('営業の専用指定だけで開き、他の目的や追加調査との混在を拒否する', async t => {
  const contexts = [
    { scope }, { scope, selection_demo: true }, { scope, research_demo: true, selection_demo: true },
    { scope: { ...scope, purpose: 'acquisition' }, selection_demo: true },
  ];
  t.mock.method(globalThis, 'fetch', async () => Response.json(contexts.shift()));
  assert.deepEqual(await readContext(token), { scope, researchDemo: false });
  assert.deepEqual(await readContext(token), { scope, researchDemo: false, selectionDemo: true });
  for (let i = 0; i < 2; i++) await assert.rejects(readContext(token), { code: 'unavailable' });
});

test('5操作は専用 POST に同じ仕事と要求を渡し、候補の同名と空一覧を保つ', async t => {
  const cases = [
    [save, { operation: save.operation, view_id }],
    [list, list, [first, second]],
    [freeze, { operation: freeze.operation, view_id, batch_id }],
    [pending, pending, [first]],
    [finish, finish],
    [pending, pending, []],
    [list, list, full],
    [{ ...freeze, candidate_ids: full.map(row => row.candidate_id) }, { operation: freeze.operation, view_id, batch_id }],
  ];
  const sent = [];
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(path, '/api/selection');
    assert.equal(options.method, 'POST');
    assert.equal(options.redirect, 'error');
    assert.equal(options.headers.Authorization, 'Bearer ' + token);
    assert.equal(options.cache, 'no-store');
    assert.ok(options.signal instanceof AbortSignal);
    const [, receipt, members] = cases[sent.length];
    sent.push(JSON.parse(options.body));
    return reply({ ...receipt, members });
  });
  for (const [request, , expected] of cases) assert.deepEqual(await selection(token, scope, request), expected);
  assert.deepEqual(sent, cases.map(([request]) => ({ ...request, scope })));
});

test('最新と未完了の根拠は一覧の種別・ID と1件の候補 ID だけを仕事と共に都度送る', async t => {
  const old = { ...detail, unverified: [] };
  const results = [{ ...latestDetail, detail }, { ...pendingDetail, detail: old }];
  const sent = [];
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(path, '/api/selection');
    assert.equal(options.method, 'POST');
    assert.equal(options.cache, 'no-store');
    sent.push(JSON.parse(options.body));
    return results.length ? reply(results.shift()) : Response.json({ status: 'error', code: 'denied' });
  });
  assert.deepEqual(await selectionDetail(token, scope, list, first), detail);
  assert.deepEqual(await selectionDetail(token, scope, pending, first), old);
  await assert.rejects(selectionDetail(token, scope, pending, first), { code: 'denied' });
  assert.deepEqual(sent, [latestDetail, pendingDetail, pendingDetail].map(request => ({ ...request, scope })));
});

test('根拠を別の操作・仕事・一覧・同名の行や別版に結び付けず、余分な項目も拒否する', async t => {
  const changes = [
    { operation: 'selection_members' }, { scope: { ...scope, purpose: 'exploration' } },
    { scope: { ...scope, work_id: id(10) } }, { scope: { ...scope, business_id: id(10) } },
    { scope: { ...scope, extra: token } }, { candidate_id: second.candidate_id }, { locator: token },
    { detail: null }, { detail: first },
    ...[{ candidate_id: second.candidate_id }, { display_name: '同名の架空候補 ' }, { run_id: id(11) },
      { source_id: second.source_id }, { source_revision: 2 }, { locator: token }, { unverified: undefined },
      { proposal_basis: '　' }, { proposal_basis: '\ud800' }, { proposal_basis: 1 }, { unverified: '未確認' },
      { unverified: ['項目', '\0'] }, { unverified: [null] }, { unverified: ['\udc00'] },
      { checked_at: '2023-02-29T00:00:00Z' }, { checked_at: '2024-02-29T00:00:00+00:00' },
      { acquired_at: '2024-02-29T00:00:00.1234567Z' }, { acquired_at: '2024-02-29T24:00:00Z' },
    ].map(change => ({ detail: { ...detail, ...change } })),
  ];
  let response;
  t.mock.method(globalThis, 'fetch', async () => reply(response));
  for (const [request, receipt, key] of [[list, latestDetail, 'view_id'], [pending, pendingDetail, 'batch_id']]) {
    for (const change of [...changes, { [key]: id(12) }]) {
      response = { ...receipt, detail, ...change };
      await assert.rejects(selectionDetail(token, scope, request, first), { code: 'unavailable' });
    }
  }
});

test('条件は Unicode 文字で数え、空・ID 不備・空集合・重複・超過を送らない', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => reply(list));
  assert.ok(condition('𠮷'.repeat(256)));
  const invalid = [
    ...['', '　 ', '\0', '\ud800', '𠮷'.repeat(257)].map(region => ({ ...save, region })),
    { ...save, industry: '' }, { ...list, view_id: id(15).toUpperCase() }, { ...pending, batch_id: '' },
    { ...finish, candidate_id: '00000000-0000-0000-0000-000000000000' },
    ...[[], [id(1), id(1)], [id(1), ''], [...full.map(row => row.candidate_id), id(1001)]]
      .map(candidate_ids => ({ ...freeze, candidate_ids })),
  ];
  for (const request of invalid) await assert.rejects(selection(token, scope, request), { code: 'invalid_input' });
  for (const request of [finish, { ...list, view_id: '' }, { ...pending, batch_id: '' }]) {
    await assert.rejects(selectionDetail(token, scope, request, first), { code: 'invalid_input' });
  }
  await assert.rejects(selectionDetail(token, scope, list, { ...first, candidate_id: '' }), { code: 'invalid_input' });
  await assert.rejects(selection(token, { ...scope, purpose: 'exploration' }, list), { code: 'invalid_input' });
  assert.equal(fetch.mock.callCount(), 0);
});

test('別の仕事・受付・候補と、順序や1件でも不正な一覧を丸ごと拒否する', async t => {
  const malformed = [
    [list, { ...list, scope: { ...scope, business_id: id(10) }, members: [] }],
    [list, { ...list, scope: { ...scope, work_id: id(10) }, members: [] }],
    [list, { ...list, view_id: id(10), members: [] }],
    [list, { ...pending, members: [] }],
    [save, save], [freeze, freeze], [finish, { ...finish, candidate_id: second.candidate_id }],
    [freeze, { operation: freeze.operation, batch_id: id(10), view_id }],
    [pending, { ...pending, batch_id: id(10), members: [] }],
    ...[undefined, [second, first], [first, first], [...full, { ...first, candidate_id: id(1001) }],
      ...[{ source_revision: 0 }, { source_revision: 2 ** 31 }, { source_revision: 1.1 },
        { display_name: ' ' }, { source_id: '' }, { run_id: null }, { candidate_id: 'x' }, { extra: token }]
        .map(change => [first, { ...second, ...change }])].map(members => [list, { ...list, members }]),
  ];
  let response;
  t.mock.method(globalThis, 'fetch', async () => reply(response));
  for (const [request, bad] of malformed) {
    response = bad;
    await assert.rejects(selection(token, scope, request), { code: 'unavailable' });
  }
});

test('JSON と展開後4 MiB の境界、拒否と競合を区別する', async t => {
  const body = JSON.stringify({ status: 'ok', result: { scope, ...list, members: [first] } });
  const limit = body + ' '.repeat(4 * 1024 * 1024 - Buffer.byteLength(body));
  const json = { headers: { 'content-type': 'application/json; charset=UTF-8' } };
  const replies = [
    new Response(limit, json), new Response(limit + ' ', json), new Response(body),
    new Response('not-json', json), new Response(null, { status: 403 }),
    Response.json({ status: 'error', code: 'conflict' }),
  ];
  t.mock.method(globalThis, 'fetch', async () => replies.shift());
  assert.deepEqual(await selection(token, scope, list), [first]);
  for (const code of ['unavailable', 'unavailable', 'unavailable', 'denied', 'conflict']) {
    await assert.rejects(selection(token, scope, list), { code });
  }
  replies.push(new Response(limit + ' ', json), new Response(null, { status: 403 }));
  await assert.rejects(selectionDetail(token, scope, pending, first), { code: 'unavailable' });
  await assert.rejects(selectionDetail(token, scope, pending, first), { code: 'denied' });
});

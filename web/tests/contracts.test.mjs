import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { ApiError, readContacts, readContext, readToken, readWork, recordContact, saveDraft } from '../src/api.ts';
import { comparisonCandidates, displayId, draftContent, isLatest, nextContact, periodLabel, sameVersion, validText } from '../src/model.ts';

function fixture(file) {
  return JSON.parse(readFileSync(new URL(`../../crates/strait-contract/tests/fixtures/${file}.json`, import.meta.url), 'utf8'));
}

const readResponse = fixture('read_work.response');
const { scope, target, candidates, drafts } = readResponse.result;
const saveRequest = fixture('save_draft.request');
const saveResponse = fixture('save_draft.response');
const token = 'b7'.repeat(32);

function browser(hash = '') {
  const store = new Map();
  const location = { pathname: '/', search: '', hash };
  return {
    location,
    history: { replaceState: (_, __, path) => {
      assert.equal(path, '/');
      location.hash = '';
    } },
    sessionStorage: {
      getItem: (key) => store.get(key),
      setItem: (key, value) => store.set(key, value),
      removeItem: (key) => store.delete(key),
    },
    store,
  };
}

test('the fragment disappears and the same tab restores only the token', () => {
  const tab = browser(`#token=${token}`);
  assert.equal(readToken(tab), token);
  assert.equal(tab.location.hash, '');
  assert.equal(readToken(tab), token);
  assert.deepEqual([...tab.store.values()], [token]);
  assert.equal(readToken(browser()), null);
});

test('a malformed token link clears the previous token and its own fragment', () => {
  const tab = browser(`#token=${token}`);
  readToken(tab);
  tab.location.hash = '#token=invalid';
  assert.equal(readToken(tab), null);
  assert.equal(tab.location.hash, '');
  assert.equal(readToken(tab), null);
});

test('context and work use only relative POST requests and the exact shared scope', async (t) => {
  const replies = [{ scope }, readResponse];
  const bodies = [{}, { operation: 'read_work', scope }];
  const urls = ['/api/context', '/api/work'];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, urls.shift());
    assert.equal(options.method, 'POST');
    assert.deepEqual(options.headers, { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` });
    assert.equal(options.redirect, 'error');
    assert.equal(options.cache, 'no-store');
    assert.equal(options.credentials, 'omit');
    assert.deepEqual(JSON.parse(options.body), bodies.shift());
    return Response.json(replies.shift());
  });

  assert.deepEqual(await readContext(token), { scope, researchDemo: false });
  assert.deepEqual(await readWork(token, scope), readResponse.result);
  assert.equal(urls.length, 0);
});

test('追加調査は専用営業デモだけに表示し、表示指定を仕事の範囲に混ぜない', async t => {
  const other = { ...scope, purpose: 'acquisition' };
  const replies = [
    { scope, research_demo: true }, { scope, research_demo: 'true' }, { scope: other, research_demo: true },
  ];
  t.mock.method(globalThis, 'fetch', async () => Response.json(replies.shift()));
  assert.deepEqual(await readContext(token), { scope, researchDemo: true });
  assert.deepEqual(await readContext(token), { scope, researchDemo: false });
  assert.deepEqual(await readContext(token), { scope: other, researchDemo: false });
});

test('a read response belonging to a different work is discarded', async (t) => {
  const other = structuredClone(readResponse);
  other.result.scope.work_id = '00000000-0000-4000-8000-000000000099';
  t.mock.method(globalThis, 'fetch', async () => Response.json(other));
  await assert.rejects(readWork(token, scope), { code: 'unavailable' });
});

test('HTTP permission failure hides a raw response and JSON denial also fails closed', async (t) => {
  const responses = [
    new Response('internal detail', { status: 403 }),
    Response.json(fixture('denied.response')),
  ];
  t.mock.method(globalThis, 'fetch', async () => responses.shift());
  await assert.rejects(readContext(token), { name: 'Error', message: 'denied', code: 'denied' });
  await assert.rejects(readWork(token, scope), { name: 'Error', message: 'denied', code: 'denied' });
});

test('save returns the saved version only after checking its request and revision', async (t) => {
  const latestVersion = { artifact_id: saveResponse.result.artifact_id, revision: 2 };
  const revised = { ...saveRequest, target: { mode: 'revise', artifact_id: latestVersion.artifact_id, revision: 1 } };
  const requests = [saveRequest, revised, revised];
  const replies = [
    saveResponse,
    { status: 'ok', result: { ...saveResponse.result, ...latestVersion } },
    { status: 'ok', result: { ...saveResponse.result, ...latestVersion, request_id: scope.business_id } },
  ];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, '/api/work');
    assert.deepEqual(JSON.parse(options.body), requests.shift());
    return Response.json(replies.shift());
  });

  assert.deepEqual(await saveDraft(token, saveRequest), { ...latestVersion, revision: 1 });
  assert.deepEqual(await saveDraft(token, revised), latestVersion);
  await assert.rejects(saveDraft(token, revised), { code: 'unavailable' });
});

test('contact writes bind the saved version and a known rejection uses only its code', async (t) => {
  const event = {
    artifact_id: drafts[0].artifact_id, revision: 1, note: '', kind: 'contacted', recorded_at: '2026-12-21T03:00:00Z',
  };
  const write = {
    operation: 'record_contact', scope, request_id: saveRequest.request_id,
    artifact_id: event.artifact_id, revision: event.revision, kind: event.kind, note: event.note,
  };
  const requests = [{ operation: 'list_contacts', scope }, write];
  const replies = [
    Response.json({ status: 'ok', result: { events: [event] } }),
    Response.json({ status: 'error', code: 'conflict', message: 'internal detail' }, { status: 409 }),
  ];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, '/api/contact');
    assert.deepEqual(JSON.parse(options.body), requests.shift());
    return replies.shift();
  });

  assert.deepEqual(await readContacts(token, scope), [event]);
  await assert.rejects(recordContact(token, write), (error) => error instanceof ApiError && error.message === 'conflict');
});

test('comparison keeps matching current candidates by ID even when names match', () => {
  const archived = { ...candidates[0], in_comparison: false };
  const corrected = { ...candidates[0], candidate_id: 'corrected' };
  const other = { ...candidates[0], candidate_id: 'another-company', industry: '植木' };
  assert.deepEqual(comparisonCandidates([archived, corrected, other, candidates[1]], target), [corrected, candidates[1]]);
  assert.deepEqual(comparisonCandidates([archived, corrected, other], { region: '別の地域', industry: '' }), []);
  const padded = { ...corrected, region: '  架空市 ', industry: '　修理' };
  assert.deepEqual(comparisonCandidates([padded], { region: '架空市', industry: '修理 ' }), [padded]);
  assert.deepEqual(comparisonCandidates([padded], padded), [padded]);
});

test('visible IDs distinguish different drafts even with identical suffixes', () => {
  const id = drafts[0].artifact_id;
  assert.equal(displayId(id, [id, id]), id.slice(-8));
  assert.equal(displayId(id, [id, 'another-' + id.slice(-8)]), id);
});

test('a revised draft retains the source versions of the saved candidate', () => {
  const saved = drafts[0];
  const candidate = { ...candidates[0], evidence: candidates[1].evidence };
  const revision = draftContent(candidate, saved, '改善した提案', '初回連絡文');
  assert.equal(revision.candidate_id, saved.draft.candidate_id);
  assert.deepEqual(revision.source_versions, saved.draft.source_versions);
  assert.deepEqual(revision.outcome_versions, []);
  assert.deepEqual(draftContent(candidate, undefined, '提案', '連絡文').source_versions, [candidates[1].evidence[0].source]);
});

test('a newer revision does not change the identity of the saved version', () => {
  const original = drafts[0];
  const revision = { ...original, revision: original.revision + 1 };
  assert.equal(sameVersion(original, revision), false);
  assert.equal(isLatest(original, [original, revision]), false);
  assert.equal(isLatest(revision, [original, revision]), true);
});

test('an unsent version and an explicit outcome have different contact transitions', () => {
  assert.deepEqual(nextContact(undefined), ['contacted']);
  assert.deepEqual(nextContact('contacted'), ['no_reply', 'replied', 'lost']);
  assert.deepEqual(nextContact('no_reply'), ['no_reply', 'replied', 'lost']);
  assert.deepEqual(nextContact('replied'), ['replied', 'lost']);
  assert.deepEqual(nextContact('lost'), []);
});

test('期間の UTC 表記が小文字でも時差は一度だけ表示する', () => {
  assert.equal(periodLabel({
    start_at: '2026-01-01t00:00:00z', end_at: '2026-01-08T01:30:00.00001Z', time_zone: '+00:00',
  }), '2026/01/01 00:00 〜 2026/01/08 01:30:00.00001 未満（UTC+00:00）');
});

test('a period keeps the exclusive end time and the supplied time zone', () => {
  assert.equal(periodLabel({
    start_at: '2026-12-09T08:05:02.5-03:30', end_at: '2026-12-09T12:00:00-03:30', time_zone: '-03:30',
  }), '2026/12/09 08:05:02.5 〜 2026/12/09 12:00 未満（UTC-03:30）');
});

test('draft validation accepts written text, including line breaks, but rejects blank and NUL', () => {
  assert.equal(validText('提案\n本文'), true);
  assert.equal(validText('　  '), false);
  assert.equal(validText('\u0085'), false);
  assert.equal(validText('\ufeff'), true);
  assert.equal(validText('提案\0'), false);
});

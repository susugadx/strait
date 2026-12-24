// 一時キーは Python から標準入力で受け取る。
import assert from 'node:assert/strict';
import { createInterface } from 'node:readline';
import { createRequire } from 'node:module';
import { isDeepStrictEqual } from 'node:util';

const { chromium } = createRequire(import.meta.url)(process.env.STRAIT_PLAYWRIGHT ?? 'playwright-core');
const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
async function checkpoint(event) {
  console.log(event);
  const { value, done } = await input.next();
  if (done) throw new Error('試験用サーバーが停止しました');
  return JSON.parse(value);
}

const notes = {
  deferred: '確認の担当が決まるまで保留する。',
  accepted: '架空の確認手順を手動で実施した。',
  rejected: '別の案は対象期間が合わないため見送る。',
  revoked: '追加許可撤回後の登録を試す。',
};
const writes = [];
const draftWrites = [];
const body = '確認した上で改訂する本文。';
const unexpectedRequests = [];
const errors = [];
let lostResponses = 0;
let reads = 0;
const browser = await chromium.launch({ executablePath: process.env.STRAIT_CHROMIUM });

async function open({ origin, token, pending }) {
  let workFixture;
  let actionGate;
  const context = await browser.newContext({
    viewport: { width: 375, height: 812 }, serviceWorkers: 'block',
  });
  const page = await context.newPage();
  const zone = await context.newCDPSession(page);
  await zone.send('Emulation.setTimezoneOverride', { timezoneId: 'UTC' });
  await page.clock.install();
  page.setDefaultTimeout(7500);
  page.on('pageerror', error => errors.push(error.name));
  await context.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) {
      unexpectedRequests.push(request.resourceType());
      return route.abort();
    }
    if (request.method() === 'GET' && (url.pathname === '/' || url.pathname === '/favicon.ico' ||
        url.pathname.startsWith('/assets/'))) return route.continue();
    if (request.method() === 'POST' && url.pathname === '/api/context') return route.continue();
    if (request.method() === 'POST' && url.pathname === '/api/work') {
      const data = request.postDataJSON();
      if (data.operation === 'read_work') {
        reads++;
        if (workFixture) {
          const apply = workFixture;
          workFixture = undefined;
          const response = await route.fetch({ maxRedirects: 0 });
          try {
            const payload = await response.json();
            assert.equal(payload.status, 'ok');
            apply(payload.result);
            return await route.fulfill({ response, json: payload });
          } finally {
            await response.dispose();
          }
        }
        return route.continue();
      }
      if (data.operation === 'save_draft' && data.draft.body === body && !draftWrites.length) {
        draftWrites.push(data);
        return route.continue();
      }
    }
    if (request.method() === 'POST' && url.pathname === '/api/action') {
      const body = request.postDataJSON();
      assert.equal(body.operation, 'record_action');
      writes.push(body);
      if (actionGate) {
        const gate = actionGate;
        actionGate = undefined;
        await gate;
      }
      if (!pending && writes.length === 1) {
        // 隔離 DB が確定した後、ブラウザーに返す応答だけを遮断する。
        const response = await route.fetch({ maxRedirects: 0 });
        assert.equal(response.ok(), true);
        assert.equal((await response.json()).status, 'ok');
        lostResponses += 1;
        return route.abort();
      }
      return route.continue();
    }
    unexpectedRequests.push(request.method());
    return route.abort();
  });
  try {
    await page.goto(origin + '/#token=' + token);
  } catch {
    throw new Error('試験用ページに接続できません');
  }
  return {
    page, zone, mockNextWork: fixture => { workFixture = fixture; },
    holdNextAction: () => {
      const { promise, resolve } = Promise.withResolvers();
      actionGate = promise;
      return resolve;
    },
  };
}

function version(page, testId, artifact, revision) {
  return page.locator(`[data-testid="${testId}"][data-artifact-id="${artifact}"][data-revision="${revision}"]`);
}

async function selectVersion(page, artifact, revision) {
  await version(page, 'saved-draft', artifact, revision).click();
  const desk = version(page, 'action-desk', artifact, revision);
  await desk.waitFor();
  return desk;
}

function action(desk, id, state) {
  return desk.locator(`[data-testid="action-item"][data-action-id="${id}"][data-disposition="${state}"]`);
}

async function checkEvents(item, dispositions, expected = notes) {
  const events = item.getByTestId('action-event');
  for (const disposition of dispositions) {
    const event = item.locator(`[data-testid="action-event"][data-disposition="${disposition}"]`);
    await event.getByText(expected[disposition], { exact: true }).waitFor();
  }
  assert.deepEqual(await events.evaluateAll(rows => rows.map(row => row.dataset.disposition)), dispositions);
}

async function fillAction(desk, disposition, note, { performedAt, reviewAt } = {}) {
  await desk.locator('#disposition').selectOption(disposition);
  await desk.locator('#action-note').fill(note);
  if (performedAt) await desk.locator('#performed-at').fill(performedAt);
  if (reviewAt) await desk.locator('#review-at').fill(reviewAt);
}

async function widthFits(page) {
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
}

function dueAction(desk, id) {
  return desk.locator(`[data-testid="due-action"][data-action-id="${id}"]`);
}

async function checkResultsSummary(page, mockNextWork, { scope, artifact_id }, currentId) {
  // 選択版への結果の混在と訂正は、既存の読取応答に架空の記録を加えて表示だけを試す。
  const other = crypto.randomUUID();
  // ID の短縮表示で区別できない場合は、同名の保存版に ID 全体を表示する。
  const sameTitleArtifact = crypto.randomUUID().slice(0, -8) + artifact_id.slice(-8);
  const sameTitleAction = crypto.randomUUID();
  const holdId = crypto.randomUUID();
  const earlierId = crypto.randomUUID();
  const unrecordedId = crypto.randomUUID();
  const confirmedId = crypto.randomUUID();
  const correctedId = crypto.randomUUID();
  mockNextWork(result => {
    const current = result.actions.findLast(row => row.action_id === currentId);
    assert.equal(current.disposition, 'accepted');
    const held = {
      ...current, action_id: holdId, disposition: 'deferred', implementation_id: null, performed_at: null,
      note: '別の確認事項は保留中。',
    };
    const earlier = {
      ...held, action_id: earlierId, note: '先に確認する保留。',
      // 文字列の日時は後でも、時差を含めるとこの期日が1時間早い。
      review_at: new Date(Date.parse(current.review_at) + 8 * 60 * 60 * 1000).toISOString().replace('Z', '+09:00'),
    };
    const previous = {
      ...current, revision: 1, action_id: other, implementation_id: crypto.randomUUID(),
      note: '以前の保存版の施策。',
    };
    // メモと期日が同じ施策でも、観測は対応する実施だけに属する。
    const unrecorded = { ...current, action_id: unrecordedId, implementation_id: crypto.randomUUID() };
    const confirmed = { ...current, action_id: confirmedId, implementation_id: crypto.randomUUID() };
    const sameTitle = result.drafts.find(draft => draft.artifact_id === artifact_id && draft.revision === 2);
    assert.ok(sameTitle);
    result.drafts.push({ ...sameTitle, artifact_id: sameTitleArtifact, revision: 1 });
    result.actions.push(held, earlier, unrecorded, confirmed, previous, {
      ...held, artifact_id: sameTitleArtifact, revision: 1, action_id: sameTitleAction, review_at: earlier.review_at,
    });
    const observation = (observation_status, finality = null, value = null) => ({
      implementation_id: current.implementation_id, outcome_id: crypto.randomUUID(), revision: 1,
      kind: scope.purpose === 'acquisition' ? 'other' : 'supported_business_result', unit: 'count',
      metric: 'receptions', observation_status, finality, value, note: '架空の観測。',
      period: { start_at: current.performed_at, end_at: current.recorded_at, time_zone: '+00:00' },
      observed_at: current.recorded_at, measurement_run_id: crypto.randomUUID(),
      source_id: crypto.randomUUID(), source_revision: 1,
    });
    const before = { ...observation('not_collected'), outcome_id: correctedId };
    const final = { ...before, revision: 3, observation_status: 'observed', finality: 'final', value: 5 };
    const zero = { ...final, revision: 4, value: 0, note: '架空の受付を再確認。' };
    const confirmedBefore = { ...observation('missing'), implementation_id: confirmed.implementation_id };
    result.outcomes.push(
      confirmedBefore, { ...confirmedBefore, revision: 2, observation_status: 'observed', finality: 'final', value: 0 },
      before,
      { ...before, revision: 2, observation_status: 'missing' },
      final, zero, { ...zero, revision: 5, source_revision: 2 },
      observation('not_collected'), observation('failed'), observation('missing'), observation('observed', 'provisional', 2),
      { ...observation('failed'), implementation_id: previous.implementation_id },
    );
    result.can_record_outcome = true;
  });
  await page.locator('#refresh').click();
  const desk = version(page, 'action-desk', artifact_id, 2);
  const current = dueAction(desk, currentId);
  const filters = desk.getByRole('group', { name: '期日の絞り込み' });
  const filter = name => filters.getByRole('button', { name, exact: true });
  await current.getByText('確認する結果あり · 未取得 1件 · 取得失敗 1件 · 欠測 1件 · 暫定 1件 · 確定 1件', { exact: true }).waitFor();
  await dueAction(desk, holdId).getByText('保留期限到来', { exact: true }).waitFor();
  assert.equal(await filter('すべて 5件').getAttribute('aria-pressed'), 'true');
  assert.equal(await dueAction(desk, other).count(), 0);
  const rowIds = testId => desk.getByTestId(testId).evaluateAll(rows => rows.map(row => row.dataset.actionId));
  const allDue = [earlierId, currentId, holdId, unrecordedId, confirmedId];
  const histories = [currentId, holdId, earlierId, unrecordedId, confirmedId];
  assert.deepEqual(await rowIds('due-action'), allDue);
  await dueAction(desk, confirmedId).getByText('確認する結果あり · 確定 1件', { exact: true }).waitFor();
  const before = reads;
  await filter('保留の再確認 2件').press('Enter');
  assert.deepEqual(await rowIds('due-action'), [earlierId, holdId]);
  assert.deepEqual(await rowIds('action-item'), histories);
  await filter('実施後の効果確認 3件').press('Enter');
  assert.deepEqual(await rowIds('due-action'), [currentId, unrecordedId, confirmedId]);
  await filter('未確定の結果あり 1件').press('Enter');
  assert.equal(await filter('未確定の結果あり 1件').getAttribute('aria-pressed'), 'true');
  assert.deepEqual(await rowIds('due-action'), [currentId]);
  await current.getByRole('button', { name: /施策 .*へ移動/ }).press('Enter');
  const details = action(desk, currentId, 'accepted');
  assert.equal(await details.evaluate(el => el === document.activeElement), true);
  const outcomeRow = revision => details.locator(
    `[data-testid="outcome-event"][data-outcome-id="${correctedId}"][data-revision="${revision}"]`,
  );
  const newer = outcomeRow(5);
  await newer.getByText('0 件', { exact: true }).waitFor();
  assert.equal(await newer.getByTestId('outcome-comparison').count(), 0);
  await newer.getByTestId('outcome-correct').press('Enter');
  const unsaved = details.getByTestId('outcome-form').locator('textarea[name="note"]');
  await unsaved.fill('比較しながら書いた未保存の注記。');

  const unmeasured = outcomeRow(1).getByTestId('outcome-comparison');
  await unmeasured.locator('summary').press('Enter');
  await unmeasured.getByText('状態　未取得 → 確定').waitFor();
  await unmeasured.getByText('実測件数　実測値なし → 0 件').waitFor();
  assert.equal(await unmeasured.getByTestId('outcome-delta').count(), 0);
  await unmeasured.locator('summary').press('Enter');
  assert.equal(await unmeasured.getAttribute('open'), null);

  const measured = outcomeRow(3).getByTestId('outcome-comparison');
  await measured.locator('summary').press('Enter');
  await measured.getByText('確定件数の訂正差　-5 件', { exact: true }).waitFor();
  await measured.getByText('実測件数　5 件 → 0 件').waitFor();
  const sourceOnly = outcomeRow(4).getByTestId('outcome-comparison');
  await sourceOnly.getByText('最新版（第 5 版）と比較 · 申告資料', { exact: true }).waitFor();
  await sourceOnly.locator('summary').press('Enter');
  await sourceOnly.getByText('確定件数の訂正差　0 件', { exact: true }).waitFor();
  await filter('結果未記録 1件').press('Enter');
  assert.deepEqual(await rowIds('due-action'), [unrecordedId]);
  assert.deepEqual(await rowIds('action-item'), histories);
  assert.equal(await unsaved.inputValue(), '比較しながら書いた未保存の注記。');
  const workDue = page.getByTestId('work-due-actions');
  await workDue.getByText('仕事全体で期日が来た施策（7件）', { exact: true }).press('Enter');
  const workRows = () => workDue.getByTestId('due-action').evaluateAll(rows => rows.map(row => row.dataset.actionId));
  const ordered = await workRows();
  assert.deepEqual(ordered.slice(0, 2), [earlierId, sameTitleAction]);
  assert.deepEqual(new Set(ordered.slice(2)), new Set([...allDue.slice(1), other]));
  assert.equal(ordered.length, 7);
  const workFilter = label => workDue.getByRole('button', { name: label, exact: true });
  await workFilter('結果未記録 1件').press('Enter');
  assert.deepEqual(await workRows(), [unrecordedId]);
  await workFilter('すべて 7件').press('Enter');
  assert.deepEqual(await rowIds('due-action'), [unrecordedId]);
  await dueAction(workDue, confirmedId).getByText('確認する結果あり · 確定 1件', { exact: true }).waitFor();
  await dueAction(workDue, currentId).getByRole('button', { name: /施策 .*へ移動/ }).press('Enter');
  assert.equal(await details.evaluate(el => el === document.activeElement), true);
  assert.equal(await unsaved.inputValue(), '比較しながら書いた未保存の注記。');
  await widthFits(page);

  await page.getByTestId('new-draft').press('Enter');
  const newBody = 'まだ保存していない新規の本文です。';
  await page.locator('#body').fill(newBody);
  const artifactKind = scope.purpose === 'acquisition' ? '原稿' : '報告';
  assert.equal(await page.getByTestId('action-desk').count(), 0);
  const previousRow = dueAction(workDue, other);
  await previousRow.getByText(artifactKind + ' ' + artifact_id + ' · 第 1 版', { exact: true }).waitFor();
  await previousRow.getByRole('button', { name: /施策 .*へ移動/ }).press('Enter');
  const previous = version(page, 'action-desk', artifact_id, 1);
  assert.equal(await previous.locator('article:focus').getAttribute('data-action-id'), other);
  await dueAction(previous, other).getByText('確認する結果あり · 取得失敗 1件', { exact: true }).waitFor();
  assert.equal(await previous.getByTestId('due-action').count(), 1);
  assert.equal(await previous.getByTestId('outcome-comparison').count(), 0);
  const previousFilters = previous.getByRole('group', { name: '期日の絞り込み' });
  assert.equal(await previousFilters.getByRole('button', { name: 'すべて 1件', exact: true })
    .getAttribute('aria-pressed'), 'true');
  await previousFilters.getByRole('button', { name: '保留の再確認 0件', exact: true }).press('Enter');
  await previous.getByText('該当する施策はありません。', { exact: true }).waitFor();
  assert.equal(await previous.getByTestId('due-action').count(), 0);
  assert.equal(await previous.getByTestId('action-item').count(), 1);
  const savedPreview = (id, revision) => version(page, 'saved-draft', id, revision).locator('.draft-preview').textContent();
  assert.equal(await savedPreview(sameTitleArtifact, 1), await savedPreview(artifact_id, 2));
  const sameTitleRow = dueAction(workDue, sameTitleAction);
  await sameTitleRow.getByText(artifactKind + ' ' + sameTitleArtifact + ' · 第 1 版', { exact: true }).waitFor();
  await sameTitleRow.getByRole('button', { name: /施策 .*へ移動/ }).press('Enter');
  const sameTitleDesk = version(page, 'action-desk', sameTitleArtifact, 1);
  assert.equal(await sameTitleDesk.locator('article:focus').getAttribute('data-action-id'), sameTitleAction);
  await page.getByTestId('new-draft').press('Enter');
  assert.equal(await page.locator('#body').inputValue(), newBody);
  await dueAction(workDue, currentId).getByRole('button', { name: /施策 .*へ移動/ }).press('Enter');
  assert.equal(await desk.locator('article:focus').getAttribute('data-action-id'), currentId);
  await newer.getByTestId('outcome-correct').press('Enter');
  assert.equal(await unsaved.inputValue(), '比較しながら書いた未保存の注記。');
  assert.equal(await filter('すべて 5件').getAttribute('aria-pressed'), 'true');
  assert.deepEqual(await rowIds('due-action'), allDue);
  assert.equal(await measured.getAttribute('open'), null);
  assert.equal(reads, before);
  await page.locator('#refresh').click();
  await current.getByText('結果未記録', { exact: true }).waitFor();
  await filter('未確定の結果あり 0件').press('Enter');
  await desk.getByText('該当する施策はありません。', { exact: true }).waitFor();
  assert.deepEqual(await rowIds('due-action'), []);
  await filter('結果未記録 1件').press('Enter');
  assert.deepEqual(await rowIds('due-action'), [currentId]);
  assert.equal(await desk.getByTestId('outcome-comparison').count(), 0);
  await workDue.getByText('仕事全体で期日が来た施策（1件）', { exact: true }).press('Enter');
  assert.deepEqual(await workRows(), [currentId]);
  await dueAction(workDue, currentId).getByText('結果未記録', { exact: true }).waitFor();
}

async function changedReport(session) {
  const { page } = await open(session);
  const desk = await selectVersion(page, session.artifact_id, 1);
  const history = action(desk, session.pending.action_id, 'deferred');
  await history.getByText(session.pending.note, { exact: true }).waitFor();
  await history.getByTestId('resolve-action').press('Enter');
  const dates = { performedAt: '2025-02-10T11:15', reviewAt: '2025-02-17T13:30' };
  await fillAction(desk, 'accepted', notes.accepted, dates);
  await page.locator('#refresh').focus();
  const refreshed = page.waitForResponse(item => new URL(item.url()).pathname === '/api/work');
  await page.keyboard.press('Enter');
  assert.ok((await refreshed).ok());
  await page.locator('#refresh:enabled:focus').waitFor();
  assert.equal(await desk.locator('#action-note').inputValue(), notes.accepted);
  await history.getByText(session.pending.note, { exact: true }).waitFor();
  await checkpoint('report-ready');
  await checkpoint('changed');

  const response = page.waitForResponse(item => new URL(item.url()).pathname === '/api/action');
  const before = reads;
  await desk.getByTestId('save-action').click();
  assert.deepEqual(await (await response).json(), {
    status: 'error', code: session.competing ? 'conflict' : 'invalid_input',
  });
  if (session.competing) {
    const final = action(desk, session.pending.action_id, 'rejected');
    await final.getByText('別の画面で見送った。', { exact: true }).waitFor();
    const local = final.getByTestId('unsaved-action');
    await local.getByText('未保存の判断 · 実施済み（UTC）', { exact: true }).waitFor();
    assert.equal(await local.locator('textarea[readonly]').inputValue(), notes.accepted);
    for (const value of Object.values(dates)) await local.getByText(value, { exact: true }).waitFor();
    const discard = local.getByRole('button', { name: 'この施策の未保存の入力を破棄' });
    await discard.waitFor();
    assert.equal(await final.locator('button, input, select').count(), 1);
    await widthFits(page);
    // 同じ版で別の施策を編集中でも、競合した入力だけを破棄できる。
    await desk.getByTestId('new-action').click();
    await fillAction(desk, 'deferred', notes.deferred, { reviewAt: dates.reviewAt });
    await discard.press('Enter');
    await local.waitFor({ state: 'detached' });
    assert.equal(await final.evaluate(el => el === document.activeElement), true);
    assert.equal(await final.locator('button, input, select').count(), 0);
    await checkEvents(final, ['deferred', 'rejected'], {
      deferred: session.pending.note, rejected: '別の画面で見送った。',
    });
    assert.equal(await desk.locator('#action-note').inputValue(), notes.deferred);
    assert.equal(await desk.locator('#review-at').inputValue(), dates.reviewAt);
    assert.equal(await desk.getByTestId('save-action').isEnabled(), true);
  } else {
    await page.getByRole('heading', { name: '最新の情報を読み込めませんでした' }).waitFor();
    assert.equal(await page.locator('#body, [data-testid="action-desk"], [data-testid="saved-draft"]').count(), 0);
    assert.equal(await page.getByTestId('work-due-actions').count(), 0);
    assert.equal(await page.getByText(session.pending.note, { exact: true }).count(), 0);
  }
  assert.equal(reads, before + 1);
  assert.equal(writes.length, 1);
  assert.deepEqual(unexpectedRequests, []);
  assert.deepEqual(errors, []);
  await checkpoint('confirmed');
}

async function recordDecisions(session) {
  const { scope, artifact_id: artifact } = session;
  assert.ok(['acquisition', 'client_operations'].includes(scope.purpose));
  const { page, zone, mockNextWork, holdNextAction } = await open(session);
  const old = await selectVersion(page, artifact, 2);
  await page.locator('#body').fill(body);
  assert.ok(!new URL(page.url()).hash, '表示 URL に一時リンクが残っています');
  assert.equal(await old.getByTestId('action-item').count(), 0);

  const hour = 60 * 60 * 1000;
  const now = Date.now();
  const localTime = hours => new Date(now + hours * hour).toISOString().slice(0, 16);
  await old.getByTestId('new-action').press('Enter');
  assert.equal(await page.evaluate(() => document.activeElement.id), 'disposition');
  await page.keyboard.press('Tab');
  assert.equal(await page.evaluate(() => document.activeElement.id), 'action-note');
  await fillAction(old, 'deferred', notes.deferred, { reviewAt: localTime(-48) });
  await old.locator('#disposition').selectOption('accepted');
  assert.equal(await old.locator('#review-at').inputValue(), '');
  await old.locator('#review-at').fill(localTime(48));
  await old.locator('#disposition').selectOption('deferred');
  assert.equal(await old.locator('#review-at').inputValue(), localTime(-48));
  await old.locator('#disposition').selectOption('accepted');
  assert.equal(await old.locator('#review-at').inputValue(), localTime(48));
  await old.locator('#disposition').selectOption('deferred');
  await widthFits(page);
  // 日時入力の Tab 停止数はブラウザーによって異なる。
  const save = old.getByTestId('save-action');
  for (let step = 0; step < 16 && !await save.evaluate(el => el === document.activeElement); step++) {
    await page.keyboard.press('Tab');
  }
  assert.equal(await save.evaluate(el => el === document.activeElement), true);
  await page.keyboard.press('Enter');
  const retry = page.getByRole('button', { name: '同じ内容で再試行' });
  await retry.waitFor();
  assert.equal(lostResponses, 1);
  assert.equal(writes.length, 1);
  assert.ok(isDeepStrictEqual(writes[0].scope, scope));
  assert.equal(writes[0].artifact_id, artifact);
  assert.equal(writes[0].revision, 2);
  assert.equal(writes[0].performed_at, null);
  assert.equal(Date.parse(writes[0].review_at), Date.parse(localTime(-48) + 'Z'));
  await checkpoint('response-lost');
  await checkpoint('retry');

  assert.equal(await retry.evaluate(el => el === document.activeElement), true);
  await page.keyboard.press('Enter');
  const deferred = action(old, writes[0].action_id, 'deferred');
  await deferred.getByTestId('action-due').waitFor();
  const listed = dueAction(old, writes[0].action_id);
  await listed.getByText('保留期限到来', { exact: true }).waitFor();
  await listed.getByRole('button', { name: /施策 .*へ移動/ }).press('Enter');
  assert.equal(await deferred.evaluate(el => el === document.activeElement), true);
  await checkEvents(deferred, ['deferred']);
  assert.equal(await old.getByTestId('action-item').count(), 1);
  assert.equal(writes.length, 2);
  assert.ok(isDeepStrictEqual(writes[0], writes[1]), '再試行で要求が変わりました');
  assert.equal(await page.locator('#body').inputValue(), body);
  assert.equal(draftWrites.length, 0);
  await checkpoint('retried');
  await checkpoint('record-decisions');

  await deferred.getByTestId('resolve-action').click();
  await fillAction(old, 'accepted', notes.accepted, { performedAt: localTime(-24), reviewAt: localTime(48) });
  await widthFits(page);
  await old.getByTestId('save-action').click();
  const implemented = action(old, writes[0].action_id, 'accepted');
  const state = implemented.getByTestId('action-state');
  await state.waitFor();
  assert.equal((await state.textContent()).trim(), '実施済み');
  await implemented.getByTestId('action-review').waitFor();
  await checkEvents(implemented, ['deferred', 'accepted']);
  assert.equal(await implemented.getByTestId('action-due').count(), 0);
  assert.equal(await old.getByTestId('due-action').count(), 0);
  assert.equal(await old.getByRole('button', { name: 'すべて 0件', exact: true }).getAttribute('aria-pressed'), 'true');
  assert.equal(await implemented.getByTestId('resolve-action').count(), 0);
  assert.equal(writes.length, 3);
  assert.equal(Date.parse(writes[2].performed_at), Date.parse(localTime(-24) + 'Z'));
  assert.equal(Date.parse(writes[2].review_at), Date.parse(localTime(48) + 'Z'));

  // 操作もデータの再取得もせず、同じ版の一覧と履歴がともに期日到来になる。
  const dueCount = version(page, 'saved-draft', artifact, 2).getByText('確認期日到来', { exact: false });
  const workSummary = page.getByTestId('work-due-actions').locator('summary');
  assert.equal(await dueCount.count(), 0);
  assert.equal(await workSummary.textContent(), '仕事全体で期日が来た施策（0件）');
  const initialReads = reads;
  assert.ok(initialReads > 0);
  await page.clock.fastForward(49 * hour);
  await implemented.getByTestId('action-due').waitFor();
  await dueCount.waitFor();
  await listed.getByText('効果確認期日到来', { exact: true }).waitFor();
  await listed.getByText('結果未記録', { exact: true }).waitFor();
  assert.equal(await workSummary.textContent(), '仕事全体で期日が来た施策（1件）');

  // 表示中に端末の時計だけが前後した場合。再表示やフォーカス、通信には頼らない。
  const due = implemented.getByTestId('action-due');
  await page.clock.setSystemTime(new Date(now));
  await page.clock.fastForward(61_000);
  await due.waitFor({ state: 'detached', timeout: 3000 });
  await dueCount.waitFor({ state: 'detached', timeout: 3000 });
  assert.equal(await old.getByTestId('due-action').count(), 0);
  assert.equal(await workSummary.textContent(), '仕事全体で期日が来た施策（0件）');
  await page.clock.setSystemTime(new Date(now + 49 * hour));
  await page.clock.fastForward(61_000);
  await due.waitFor({ timeout: 3000 });
  await dueCount.waitFor({ timeout: 3000 });
  assert.equal(reads, initialReads);

  // 時計だけを動かし、タブの再表示とフォーカス復帰を別々に検査する。
  await page.clock.setSystemTime(new Date(now));
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await implemented.getByTestId('action-due').waitFor({ state: 'detached' });
  await dueCount.waitFor({ state: 'detached' });
  await page.clock.setSystemTime(new Date(now + 49 * hour));
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await implemented.getByTestId('action-due').waitFor();
  await dueCount.waitFor();
  assert.equal(reads, initialReads);
  // 保留と実施の混在、観測の訂正、別版を読取応答上で照合する。
  await checkResultsSummary(page, mockNextWork, session, writes[0].action_id);

  assert.equal(await page.locator('#body').inputValue(), body);
  await old.getByTestId('new-action').click();
  const unsavedNote = '改訂とは別の確認事項';
  await fillAction(old, 'deferred', unsavedNote, { reviewAt: localTime(72) });
  await old.getByRole('button', { name: '保留の再確認 0件', exact: true }).press('Enter');
  assert.equal(await old.getByTestId('due-action').count(), 0);
  assert.equal(await old.locator('#disposition').inputValue(), 'deferred');
  assert.equal(await old.locator('#action-note').inputValue(), unsavedNote);
  assert.equal(await old.locator('#review-at').inputValue(), localTime(72));
  assert.equal(await page.locator('#body').inputValue(), body);
  assert.equal(await version(page, 'saved-draft', artifact, 2).getAttribute('aria-pressed'), 'true');
  await page.getByTestId('save-draft').press('Enter');
  const revised = version(page, 'action-desk', artifact, 3);
  await revised.waitFor();
  assert.equal(draftWrites.length, 1);
  assert.deepEqual(draftWrites[0].target, { mode: 'revise', artifact_id: artifact, revision: 2 });
  assert.equal(writes.length, 3);
  assert.equal(await revised.getByTestId('action-item').count(), 0);
  await revised.getByTestId('new-action').click();
  await fillAction(revised, 'rejected', notes.rejected);
  await revised.getByTestId('save-action').click();
  const rejected = revised.locator('[data-testid="action-item"][data-disposition="rejected"]');
  await checkEvents(rejected, ['rejected']);
  assert.equal(await revised.getByTestId('action-item').count(), 1);
  assert.equal(writes.length, 4);
  assert.equal(writes[3].revision, 3);
  assert.notEqual(writes[3].action_id, writes[0].action_id);
  assert.equal(writes[3].performed_at, null);
  assert.equal(writes[3].review_at, null);

  await selectVersion(page, artifact, 2);
  await checkEvents(implemented, ['deferred', 'accepted']);
  assert.equal(await old.getByTestId('action-item').count(), 1);
  await old.getByTestId('new-action').click();
  assert.equal(await old.locator('#action-note').inputValue(), unsavedNote);
  assert.equal(await old.locator('#review-at').inputValue(), localTime(72));
  // 端末は既に49時間先。端末で過去の実施でもサーバーの記録時点では未来になり得る。
  await fillAction(old, 'accepted', unsavedNote, { performedAt: localTime(24), reviewAt: localTime(72) });
  const workDue = page.getByTestId('work-due-actions');
  await workSummary.press('Enter');
  const workRow = dueAction(workDue, writes[0].action_id);
  const move = workRow.getByRole('button', { name: /施策 .*へ移動/ });
  const future = page.waitForResponse(response => new URL(response.url()).pathname === '/api/action');
  const releaseAction = holdNextAction();
  try {
    await old.getByTestId('save-action').click();
    await workRow.locator('button:disabled').waitFor();
    assert.equal(await version(page, 'saved-draft', artifact, 2).getAttribute('aria-pressed'), 'true');
  } finally {
    releaseAction();
  }
  assert.deepEqual(await (await future).json(), { status: 'error', code: 'denied' });
  const warning = old.locator('#action-notice:focus');
  await warning.waitFor();
  assert.match(await warning.textContent(), /実施日時.*サーバーの現在時刻/);
  assert.equal(await old.locator('#performed-at').inputValue(), localTime(24));
  assert.equal(await old.locator('#action-note').inputValue(), unsavedNote);
  assert.equal(await old.getByTestId('save-action').isEnabled(), true);
  assert.equal(await old.getByTestId('action-item').count(), 1);
  assert.equal(writes.length, 5);
  await old.locator('#disposition').selectOption('deferred');
  await zone.send('Emulation.setTimezoneOverride', { timezoneId: 'Asia/Tokyo' });
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  const resetTime = old.getByRole('button', { name: 'すべての日時を消して Asia/Tokyo で入力' });
  await resetTime.waitFor();
  assert.equal(await old.getByTestId('save-action').isDisabled(), true);
  assert.equal(await old.locator('#review-at').inputValue(), localTime(72));
  const review = implemented.getByTestId('action-review').locator('time');
  const printed = await page.evaluate(iso => new Intl.DateTimeFormat('ja-JP', {
    timeZone: 'Asia/Tokyo', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', timeZoneName: 'longOffset',
  }).format(new Date(iso)), writes[2].review_at);
  assert.equal(await review.textContent(), printed);
  await resetTime.click();
  assert.equal(await old.locator('#action-note').inputValue(), unsavedNote);
  assert.equal(await old.locator('#review-at').inputValue(), '');
  await fillAction(old, 'rejected', notes.revoked);
  await checkpoint('decisions-saved');
  await checkpoint('revoke-append');

  const denial = page.waitForResponse(response => new URL(response.url()).pathname === '/api/action');
  await old.getByTestId('save-action').click();
  assert.deepEqual(await (await denial).json(), { status: 'error', code: 'denied' });
  await page.getByText('この操作は許可されていません。保存版と履歴を確認してください。', { exact: true }).waitFor();
  await checkEvents(implemented, ['deferred', 'accepted']);
  assert.equal(await old.getByTestId('new-action').count(), 0);
  assert.equal(await old.getByTestId('resolve-action').count(), 0);
  assert.equal(await old.getByTestId('save-action').count(), 0);
  assert.equal(await page.getByTestId('saved-draft').count(), 3);
  await workSummary.press('Enter');
  await move.press('Enter');
  assert.equal(await implemented.evaluate(el => el === document.activeElement), true);
  await widthFits(page);
  await checkpoint('append-revoked');
  await checkpoint('revoke-read');

  await page.getByRole('button', { name: '最新を読み込む' }).click();
  await page.getByRole('heading', { name: 'この仕事を開けません' }).waitFor();
  for (const id of ['action-desk', 'action-item', 'due-actions', 'work-due-actions', 'outcome-comparison', 'saved-draft', 'evidence']) {
    assert.equal(await page.getByTestId(id).count(), 0);
  }
  assert.equal(await page.locator('#body').count(), 0);
  await widthFits(page);
  assert.equal(writes.length, 6);
  assert.deepEqual(unexpectedRequests, []);
  assert.deepEqual(errors, []);
  await checkpoint('read-revoked');
}

try {
  const session = await checkpoint('open');
  if (session.pending) await changedReport(session);
  else await recordDecisions(session);
} finally {
  await browser.close();
  process.stdin.destroy();
}

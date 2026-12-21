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
  return { page, zone };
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
  const { page, zone } = await open(session);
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
  assert.equal(await implemented.getByTestId('resolve-action').count(), 0);
  assert.equal(writes.length, 3);
  assert.equal(Date.parse(writes[2].performed_at), Date.parse(localTime(-24) + 'Z'));
  assert.equal(Date.parse(writes[2].review_at), Date.parse(localTime(48) + 'Z'));

  // 操作もデータの再取得もせず、同じ版の一覧と履歴がともに期日到来になる。
  const dueCount = version(page, 'saved-draft', artifact, 2).getByText('確認期日到来', { exact: false });
  assert.equal(await dueCount.count(), 0);
  const initialReads = reads;
  assert.ok(initialReads > 0);
  await page.clock.fastForward(49 * hour);
  await implemented.getByTestId('action-due').waitFor();
  await dueCount.waitFor();

  // 表示中に端末の時計だけが前後した場合。再表示やフォーカス、通信には頼らない。
  const due = implemented.getByTestId('action-due');
  await page.clock.setSystemTime(new Date(now));
  await page.clock.fastForward(61_000);
  await due.waitFor({ state: 'detached', timeout: 3000 });
  await dueCount.waitFor({ state: 'detached', timeout: 3000 });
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

  assert.equal(await page.locator('#body').inputValue(), body);
  await old.getByTestId('new-action').click();
  const unsavedNote = '改訂とは別の確認事項';
  await fillAction(old, 'deferred', unsavedNote, { reviewAt: localTime(72) });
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
  const future = page.waitForResponse(response => new URL(response.url()).pathname === '/api/action');
  await old.getByTestId('save-action').click();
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
  await widthFits(page);
  await checkpoint('append-revoked');
  await checkpoint('revoke-read');

  await page.getByRole('button', { name: '最新を読み込む' }).click();
  await page.getByRole('heading', { name: 'この仕事を開けません' }).waitFor();
  for (const id of ['action-desk', 'action-item', 'saved-draft', 'evidence']) {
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

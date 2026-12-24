// 一時キーは Python から標準入力で受け取る。
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { createInterface } from 'node:readline';

const { chromium } = createRequire(import.meta.url)(process.env.STRAIT_PLAYWRIGHT ?? 'playwright-core');
const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();

async function checkpoint(event) {
  console.log(event);
  const { value, done } = await input.next();
  if (done) throw new Error('試験用サーバーが停止しました');
  return JSON.parse(value);
}

async function open(browser, { origin, token, report }, writes, unexpected, errors) {
  const context = await browser.newContext({
    viewport: { width: 375, height: 812 }, serviceWorkers: 'block', timezoneId: 'UTC',
  });
  const page = await context.newPage();
  page.setDefaultTimeout(7500);
  page.on('pageerror', error => errors.push(error.name));
  await context.route('**/*', async route => {
    const request = route.request();
    const { origin: destination, pathname } = new URL(request.url());
    const method = request.method();
    if (destination === origin) {
      if (method === 'GET' && (pathname === '/' || pathname === '/favicon.ico' || pathname.startsWith('/assets/'))) {
        return route.continue();
      }
      if (method === 'POST') {
        if (pathname === '/api/context') return route.continue();
        if (pathname === '/api/work') {
          const { operation } = request.postDataJSON();
          if (operation === 'read_work' || (report && operation === 'save_draft')) return route.continue();
        }
        if (report && pathname === '/api/action' && request.postDataJSON().operation === 'record_action') {
          return route.continue();
        }
        if (pathname === '/api/outcome') {
          writes.push(request.postDataJSON());
          if (writes.length === 1) {
            // DB への保存を待ち、ブラウザーへの応答だけを遮断する。
            const response = await route.fetch({ maxRedirects: 0 });
            try {
              assert.ok(response.ok());
              assert.equal((await response.json()).status, 'ok');
            } finally {
              await response.dispose();
            }
            return route.abort();
          }
          return route.continue();
        }
      }
    }
    unexpected.push({ method, external: destination !== origin, resource: request.resourceType() });
    return route.abort();
  });
  try {
    await page.goto(origin + '/#token=' + token);
  } catch {
    throw new Error('試験用ページに接続できません');
  }
  return page;
}

function savedVersion(page, id, { artifact_id, revision }) {
  return page.locator(`[data-testid="${id}"][data-artifact-id="${artifact_id}"][data-revision="${revision}"]`);
}

async function selectAction(page, action) {
  await savedVersion(page, 'saved-draft', action).click();
  const desk = savedVersion(page, 'action-desk', action);
  const item = desk.locator(`[data-testid="action-item"][data-action-id="${action.action_id}"][data-disposition="accepted"]`);
  await item.waitFor();
  return item;
}

async function checkReport(page, pending) {
  const comparison = page.locator('#comparison');
  const rows = comparison.getByTestId('comparison-table').locator('tbody tr');
  const reception = pending ? '未取得' : '0 件';
  await rows.nth(1).getByText(reception, { exact: true }).waitFor();
  assert.deepEqual(await rows.nth(0).getByRole('cell').allTextContents(), ['20 件', '10 件', '減少']);
  assert.deepEqual(await rows.nth(1).getByRole('cell').allTextContents(), [
    '8 件', reception, pending ? '不明' : '減少',
  ]);
  await comparison.getByTestId('assessment').getByText(
    pending ? '確認できるまで判断を保留します。' : '原因は未確定です。', { exact: false },
  ).waitFor();
  const details = comparison.locator('details.report-sources');
  if (!await details.evaluate(node => node.open)) await details.locator('summary').click();
  const evidence = details.getByTestId('evidence');
  assert.equal(await evidence.count(), 2);
  // 架空資料の前期と後期は同じ版番号でも出典 ID と対象期間が異なる。
  const sources = [
    {
      id: '00000000-0000-4000-8000-000000000302', revision: 1,
      period: '2026/12/01 00:00 〜 2026/12/08 00:00 未満（UTC+09:00）', acquiredAt: '2026-12-16 00:00:00Z',
    },
    {
      id: '00000000-0000-4000-8000-000000000303', revision: pending ? 1 : 2,
      period: '2026/12/08 00:00 〜 2026/12/15 00:00 未満（UTC+09:00）',
      acquiredAt: pending ? '2026-12-16 00:00:00Z' : '2026-12-17 00:00:00Z',
    },
  ];
  for (const [index, { id, revision, period, acquiredAt }] of sources.entries()) {
    const item = evidence.nth(index);
    assert.equal(await item.getAttribute('data-revision'), String(revision));
    await item.getByText(`第 ${revision} 版`, { exact: true }).waitFor();
    await item.getByText(`出典 ID ${id}`, { exact: true }).waitFor();
    await item.getByText(`資料の期間 ${period}`, { exact: true }).waitFor();
    const acquired = item.locator('time').first();
    await acquired.waitFor();
    assert.equal(await acquired.innerText(), acquiredAt);
  }
}

async function prepareReport(page, report) {
  await checkReport(page, true);
  assert.equal(await page.getByTestId('saved-draft').count(), 0);
  for (const [name, value] of Object.entries(report.fields)) await page.locator('#' + name).fill(value);
  await page.getByTestId('save-draft').click();
  await page.getByTestId('saved-draft').getByText(report.fields.body, { exact: true }).waitFor();
  await checkpoint('report-saved');
  const version = await checkpoint('record-hold');
  await savedVersion(page, 'saved-draft', version).click();
  const desk = savedVersion(page, 'action-desk', version);
  await desk.getByTestId('new-action').click();
  await desk.locator('#disposition').selectOption('deferred');
  await desk.locator('#action-note').fill(report.deferred_note);
  await desk.locator('#review-at').fill(report.deferred_review_at.slice(0, 16));
  await desk.getByTestId('save-action').click();
  const pending = desk.locator('[data-testid="action-item"][data-disposition="deferred"]');
  await pending.getByText(report.deferred_note, { exact: true }).waitFor();
  assert.equal(await pending.getByTestId('outcome-new').count(), 0);
  await checkpoint('report-deferred');

  const actionId = await checkpoint('record-implementation');
  const item = desk.locator(`[data-testid="action-item"][data-action-id="${actionId}"]`);
  await item.getByTestId('resolve-action').click();
  await desk.locator('#disposition').selectOption('accepted');
  await desk.locator('#action-note').fill(report.implemented_note);
  await desk.locator('#performed-at').fill(report.performed_at.slice(0, 16));
  await desk.locator('#review-at').fill(report.review_at.slice(0, 16));
  await desk.getByTestId('save-action').click();
  await item.getByTestId('action-state').filter({ hasText: /^実施済み$/u }).waitFor();
  await item.getByText(report.deferred_note, { exact: true }).waitFor();
  await item.getByText(report.implemented_note, { exact: true }).waitFor();
  await checkpoint('report-implemented');

  const fields = await checkpoint('revise-report');
  await page.locator('#refresh').click();
  const latest = page.getByTestId('apply-latest');
  await latest.waitFor();
  await checkReport(page, true);
  await latest.click();
  await checkReport(page, false);
  for (const [name, value] of Object.entries(fields)) await page.locator('#' + name).fill(value);
  await page.getByTestId('save-draft').click();

  const revised = { ...version, revision: 2 };
  const revisedDraft = savedVersion(page, 'saved-draft', revised);
  await revisedDraft.getByText(fields.body, { exact: true }).waitFor();
  await revisedDraft.click();
  await checkReport(page, false);
  const revisedDesk = savedVersion(page, 'action-desk', revised);
  await revisedDesk.waitFor();
  assert.equal(await revisedDesk.getByTestId('action-item').count(), 0);

  await savedVersion(page, 'saved-draft', version).click();
  await checkReport(page, true);
  assert.equal(await page.locator('#body').inputValue(), report.fields.body);
  await item.getByTestId('action-state').filter({ hasText: /^実施済み$/u }).waitFor();
  await item.getByText(report.deferred_note, { exact: true }).waitFor();
  await item.getByText(report.implemented_note, { exact: true }).waitFor();
  await checkpoint('report-revised');
}

function field(form, name) {
  return form.locator(`[name="${name}"]`);
}

function outcomeVersion(item, id, revision) {
  return item.locator(`[data-testid="outcome-event"][data-outcome-id="${id}"][data-revision="${revision}"]`);
}

async function widthFits(page) {
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
}

function checkFirstWrite(request, expected) {
  const { request_id, outcome_id, period, ...fields } = request;
  const { period: expectedPeriod, ...expectedFields } = expected;
  assert.deepEqual(fields, expectedFields);
  for (const id of [request_id, outcome_id]) {
    assert.match(id, /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/u);
  }
  assert.deepEqual(period, expectedPeriod);
}

async function exercise(page, { original, other, first, corrected_note }, writes) {
  const otherItem = await selectAction(page, other);
  await otherItem.getByTestId('outcome-new').waitFor();
  assert.equal(await otherItem.getByTestId('outcome-event').count(), 0);
  if (first.scope.purpose === 'client_operations') await checkReport(page, false);
  const item = await selectAction(page, original);
  if (first.scope.purpose === 'client_operations') await checkReport(page, true);
  assert.ok(!new URL(page.url()).hash, '表示 URL に一時リンクが残っています');
  await item.getByTestId('outcome-new').press('Enter');
  const form = item.getByTestId('outcome-form');
  await field(form, 'metric').selectOption(first.metric);
  for (const [name, value] of Object.entries({
    start: first.period.start_at.slice(0, 16), end: first.period.end_at.slice(0, 16),
  })) await field(form, name).fill(value);
  if (first.scope.purpose === 'client_operations') {
    // 画面の時計を観測開始まで戻したまま、新規・再送・訂正を行う。
    await page.clock.setFixedTime(new Date(first.period.start_at));
    await field(form, 'startSeconds').fill('15.000001');
    await field(form, 'endSeconds').fill('59.999999');
  }
  await field(form, 'status').selectOption('not_collected');
  assert.equal(await field(form, 'value').isVisible(), false);
  await field(form, 'note').fill(first.note);
  assert.equal(await field(form, 'zone').inputValue(), '');
  await form.getByTestId('outcome-save').click();
  await form.getByRole('alert').filter({ hasText: '時差を入力' }).waitFor();
  assert.equal(writes.length, 0);
  await field(form, 'zone').fill(first.period.time_zone);
  await widthFits(page);
  await form.getByTestId('outcome-save').click();
  const retry = page.locator('#retry-write');
  await retry.waitFor();
  assert.equal(writes.length, 1);
  checkFirstWrite(writes[0], first);
  await checkpoint('response-lost');
  await checkpoint('retry');

  await retry.press('Enter');
  const id = writes[0].outcome_id;
  const pending = outcomeVersion(item, id, 1);
  await pending.getByText(/未取得/).waitFor();
  await pending.getByText(first.note, { exact: true }).waitFor();
  assert.doesNotMatch(await pending.innerText(), /0\s*件/u);
  assert.equal(await item.getByTestId('outcome-event').count(), 1);
  assert.equal(writes.length, 2);
  assert.deepEqual(writes[1], writes[0], '再試行で要求が変わりました');
  await checkpoint('retried');
  const parallelId = await checkpoint('correct');

  await pending.getByTestId('outcome-correct').click();
  for (const name of ['metric', 'start', 'end', 'zone']) assert.ok(await field(form, name).isDisabled());
  await field(form, 'status').selectOption('final');
  await field(form, 'value').fill('0');
  await field(form, 'note').fill(corrected_note);
  await widthFits(page);
  await form.getByTestId('outcome-save').click();
  const corrected = outcomeVersion(item, id, 2);
  const independent = outcomeVersion(item, parallelId, 1);
  await corrected.getByText(corrected_note, { exact: true }).waitFor();
  for (const version of [pending, corrected]) await version.getByText('観測ID ' + id, { exact: true }).waitFor();
  await independent.getByText('観測ID ' + parallelId, { exact: true }).waitFor();
  assert.match(await independent.innerText(), /未取得/u);
  assert.match(await corrected.innerText(), /確定/u);
  assert.match(await corrected.innerText(), /0\s*件/u);
  assert.match(await pending.innerText(), /未取得/u);
  assert.equal(await pending.getByTestId('outcome-correct').count(), 0);
  assert.equal(await item.getByTestId('outcome-event').count(), 3);
  assert.equal(await item.getByTestId('outcome-correct').count(), 2);
  assert.equal(writes.length, 3);
  const { request_id, ...correctedFields } = writes[2];
  const { request_id: initialRequest, ...originalFields } = writes[0];
  assert.notEqual(request_id, initialRequest);
  assert.deepEqual(correctedFields, {
    ...originalFields, expected_revision: 1, observation_status: 'observed', finality: 'final',
    value: 0, note: corrected_note,
  });

  // 追記許可があっても、記録時点で未終了の観測は保存できない。
  await item.getByTestId('outcome-new').click();
  await field(form, 'start').fill(first.period.start_at.slice(0, 16));
  await field(form, 'startSeconds').fill('30');
  await field(form, 'end').fill('2999-01-01T10:00');
  await field(form, 'zone').fill(first.period.time_zone);
  await field(form, 'status').selectOption('missing');
  await field(form, 'note').fill('架空の資料を確認中');
  const future = page.waitForResponse(response => new URL(response.url()).pathname === '/api/outcome');
  await form.getByTestId('outcome-save').click();
  assert.deepEqual(await (await future).json(), { status: 'error', code: 'denied' });
  await page.locator('#action-notice').filter({ hasText: '観測の終了日時' }).waitFor();
  assert.equal(await field(form, 'end').inputValue(), '2999-01-01T10:00');
  assert.equal(await item.getByTestId('outcome-event').count(), 3);
  await form.getByText('入力を破棄').click();
  await checkpoint('future-rejected');

  // 改訂版の別施策には履歴がなく、元の施策に戻ると両版が読める。
  await selectAction(page, other);
  assert.equal(await otherItem.getByTestId('outcome-event').count(), 0);
  assert.equal(await otherItem.getByTestId('outcome-correct').count(), 0);
  await selectAction(page, original);
  await pending.waitFor();
  await corrected.waitFor();
  await corrected.getByTestId('outcome-correct').click();
  await field(form, 'note').fill('追記許可の撤回後にこの訂正を試す。');
  await checkpoint('corrected');
  await checkpoint('revoke-append');

  const denied = page.waitForResponse(response => new URL(response.url()).pathname === '/api/outcome');
  await form.getByTestId('outcome-save').click();
  assert.deepEqual(await (await denied).json(), { status: 'error', code: 'denied' });
  await item.getByText('結果は閲覧のみです。', { exact: true }).waitFor();
  assert.equal(await item.getByTestId('outcome-correct').count(), 0);
  await page.locator('#action-notice').filter({ hasText: '許可されていません' }).waitFor();
  await pending.waitFor();
  await corrected.waitFor();
  assert.equal(await item.getByTestId('outcome-event').count(), 3);
  assert.equal(await item.getByTestId('outcome-new').count(), 0);
  assert.equal(await item.getByTestId('outcome-form').count(), 0);
  await savedVersion(page, 'action-desk', original).getByTestId('new-action').waitFor();
  await widthFits(page);
  await checkpoint('append-revoked');
  await checkpoint('revoke-read');

  await page.locator('#refresh').click();
  await page.getByRole('heading', { name: 'この仕事を開けません' }).waitFor();
  for (const id of ['saved-draft', 'action-desk', 'action-item', 'outcome-event', 'outcome-form']) {
    assert.equal(await page.getByTestId(id).count(), 0);
  }
  await widthFits(page);
  assert.equal(writes.length, 5);
}

const browser = await chromium.launch({ executablePath: process.env.STRAIT_CHROMIUM });
try {
  const session = await checkpoint('open');
  const writes = [];
  const unexpected = [];
  const errors = [];
  const page = await open(browser, session, writes, unexpected, errors);
  if (session.report) await prepareReport(page, session.report);
  const measurement = await checkpoint('measure');
  await page.locator('#refresh').click();
  await exercise(page, measurement, writes);
  assert.deepEqual(unexpected, []);
  assert.deepEqual(errors, []);
  await checkpoint('read-revoked');
} finally {
  await browser.close();
  process.stdin.destroy();
}

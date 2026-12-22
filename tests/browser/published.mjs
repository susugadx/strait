// 一時キーは標準入力だけで受け取り、ファイルやログに残さない。
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { createInterface } from 'node:readline';
import { unitDownloads } from './unit-download.mjs';

const { chromium } = createRequire(import.meta.url)(process.env.STRAIT_PLAYWRIGHT ?? 'playwright-core');
const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();

async function checkpoint(event) {
  console.log(event);
  const { value, done } = await input.next();
  if (done) throw new Error('試験用サーバーが停止しました');
  return JSON.parse(value);
}

async function checkReport(page, amount, receptions) {
  const unit = page.getByTestId('unit-cost');
  await unit.getByText(amount + ' 円/件', { exact: true }).waitFor();
  await unit.getByText('12,000 円', { exact: true }).waitFor();
  await unit.getByText(receptions + ' 件', { exact: true }).waitFor();
  const row = page.getByTestId('comparison-table').getByRole('row', { name: /^実受付/ });
  assert.equal(await row.getByRole('cell').nth(1).innerText(), receptions + ' 件');
  await unit.getByRole('heading').locator('..').getByText('確定', { exact: true }).waitFor();
}

async function refresh(page) {
  await page.locator('#refresh').click();
  await page.locator('#refresh:enabled').waitFor();
}

const browser = await chromium.launch({ executablePath: process.env.STRAIT_CHROMIUM });
try {
  const { origin, token, scope, before, fields } = await checkpoint('open');
  const context = await browser.newContext({
    viewport: { width: 375, height: 812 }, serviceWorkers: 'block',
  });
  const unexpected = [];
  const errors = [];
  let saves = 0;
  await context.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === origin) {
      if (request.method() === 'GET') return route.continue();
      if (request.method() === 'POST' && url.pathname === '/api/context') return route.continue();
      if (request.method() === 'POST' && url.pathname === '/api/work') {
        const { operation } = request.postDataJSON();
        if (operation === 'read_work') return route.continue();
        if (operation === 'save_draft' && saves === 0) {
          saves += 1;
          return route.continue();
        }
      }
    }
    unexpected.push(request.method());
    return route.abort();
  });

  const page = await context.newPage();
  page.setDefaultTimeout(7500);
  page.on('pageerror', error => errors.push(error.name));
  const csv = unitDownloads(page, { scope, before });
  const body = page.locator('#body');
  const newDraft = page.getByTestId('new-draft');
  const saveDraft = page.getByTestId('save-draft');
  const applyLatest = page.getByTestId('apply-latest');
  const waiting = page.getByText(/資料の確認が済むまで、最新の比較を保留しています。/);

  try {
    await page.goto(origin + '/#token=' + token);
  } catch {
    throw new Error('試験用ページに接続できません');
  }
  await checkReport(page, '1,500', '8');
  assert.equal(new URL(page.url()).hash, '');
  for (const [name, text] of Object.entries(fields)) await page.locator('#' + name).fill(text);
  await saveDraft.click();
  await page.getByText('下書きを保存しました · 第 1 版', { exact: true }).waitFor();
  await page.locator('#refresh:enabled').waitFor();
  await newDraft.click();
  const pendingDraft = Object.entries(fields).map(([name, text]) => [name, '追記案 ' + text]);
  for (const [name, text] of pendingDraft) await page.locator('#' + name).fill(text);
  await checkpoint('saved');

  const { version, original } = await checkpoint('waiting');
  const savedDraft = page.locator('[data-testid="saved-draft"][data-artifact-id="' + version.artifact_id
    + '"][data-revision="' + version.revision + '"]');
  await refresh(page);
  await waiting.waitFor();
  await savedDraft.click();
  await checkReport(page, '1,500', '8');
  assert.equal(await newDraft.isEnabled(), true);
  await newDraft.click();
  for (const [name, text] of pendingDraft) {
    const field = page.locator('#' + name);
    assert.equal(await field.inputValue(), text);
    assert.equal(await field.isEditable(), false);
  }
  assert.equal(await saveDraft.isDisabled(), true);
  assert.equal(await page.getByTestId('unit-download').count(), 0);

  // タブごと再訪した場合には、新しい報告の作成は引き続き禁止する。
  const [response] = await Promise.all([
    page.waitForResponse(item => new URL(item.url()).pathname === '/api/work'
      && item.request().postDataJSON()?.operation === 'read_work'),
    page.reload(),
  ]);
  assert.equal(response.ok(), true);
  assert.deepEqual(response.request().postDataJSON(), { operation: 'read_work', scope });
  const paused = await response.json();
  assert.equal(paused.status, 'ok');
  assert.deepEqual(paused.result.scope, scope);
  assert.equal(paused.result.current_status, 'waiting');
  assert.deepEqual(paused.result.sources, []);
  assert.equal(paused.result.comparison, null);
  assert.equal(Object.hasOwn(paused.result, 'unit_cost'), false);

  await waiting.waitFor();
  assert.equal(await newDraft.isDisabled(), true);
  assert.equal(await saveDraft.isDisabled(), true);
  assert.equal(await savedDraft.getAttribute('aria-pressed'), 'false');
  assert.equal(await body.inputValue(), '');
  for (const id of ['comparison-table', 'unit-cost', 'unit-download', 'apply-latest']) {
    assert.equal(await page.getByTestId(id).count(), 0);
  }
  csv.expectCount(0);

  await savedDraft.click();
  await checkReport(page, '1,500', '8');
  assert.equal(await applyLatest.count(), 0);
  assert.equal(await body.inputValue(), fields.body);
  await csv.check(original, version);
  const edited = '受付資料の確認後に、報告文を見直します。';
  await body.fill(edited);
  await checkpoint('waiting-checked');

  await checkpoint('restored');
  await refresh(page);
  assert.equal(await waiting.count(), 0);
  assert.equal(await newDraft.isEnabled(), true);
  await newDraft.click();
  await checkReport(page, '1,500', '8');
  await savedDraft.click();
  assert.equal(await body.inputValue(), edited);
  await checkpoint('restored-checked');

  const latest = await checkpoint('corrected');
  await refresh(page);
  await checkReport(page, '1,500', '8');
  await applyLatest.click();
  await checkReport(page, '2,400', '5');
  assert.equal(await body.inputValue(), edited);
  await csv.check(latest);

  await checkpoint('edited-latest');
  await checkpoint('again');
  await refresh(page);
  await waiting.waitFor();
  await checkReport(page, '1,500', '8');
  assert.equal(await saveDraft.isDisabled(), true);
  assert.equal(await body.inputValue(), edited);
  await csv.check(original, version);
  await checkpoint('original-checked');
  await checkpoint('again-restored');
  await refresh(page);
  await checkReport(page, '2,400', '5');
  assert.equal(await body.inputValue(), edited);
  assert.equal(await saveDraft.isEnabled(), true);
  await page.getByRole('button', { name: '保存時の資料に戻す' }).click();
  await checkReport(page, '1,500', '8');
  assert.equal(await body.inputValue(), edited);

  csv.expectCount(3);
  assert.equal(saves, 1);
  assert.deepEqual(unexpected, []);
  assert.deepEqual(errors, []);
  await context.close();
} finally {
  await browser.close();
  process.stdin.destroy();
}

// 隔離環境の一時キーは標準入力から受け取る。
import assert from 'node:assert/strict';
import { savePageDetails } from './file_period.mjs';
import { createRequire } from 'node:module';
import { createInterface } from 'node:readline';

const { chromium } = createRequire(import.meta.url)(process.env.STRAIT_PLAYWRIGHT ?? 'playwright-core');
const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const reportPath = '/api/file-report';
const [first, second, third] = ['2020-01-01', '2020-01-02', '2020-01-03'];

async function checkpoint(event) {
  console.log(event);
  const { value, done } = await input.next();
  if (done) throw new Error('試験用サーバーが停止しました');
  return JSON.parse(value);
}

async function readReport(page, panel, scope, medium, revision, error) {
  const [response] = await Promise.all([
    page.waitForResponse(response => response.request().method() === 'POST' && new URL(response.url()).pathname === reportPath),
    panel.getByRole('button', { name: '実績を照会' }).click(),
  ]);
  assert.deepEqual(response.request().postDataJSON(), {
    operation: 'read_file_report', scope, medium, ...(revision === undefined ? {} : { revision }),
  });
  assert.equal(response.headers()['cache-control'], 'no-store');
  const body = await response.json();
  if (error) {
    assert.deepEqual(body, { status: 'error', code: error });
    return;
  }
  assert.equal(body.status, 'ok');
  assert.deepEqual(body.result.scope, scope);
  return body.result;
}

function observation(panel, date) {
  return panel.getByRole('group', { name: `${date} の実績`, exact: true });
}

function valueFor(observation, label) {
  return observation.getByText(label, { exact: true }).locator('xpath=ancestor-or-self::dt[1]/following-sibling::dd[1]');
}

async function countAt(panel, date, label, value, finality) {
  const reading = valueFor(observation(panel, date), label);
  await reading.getByText(`${value} 件`, { exact: true }).waitFor();
  await reading.getByText(finality, { exact: true }).waitFor();
}

async function noReport(panel) {
  assert.equal(await panel.getByTestId('file-comparison').count(), 0);
  assert.equal(await panel.getByText('出典 ID・版', { exact: true }).count(), 0);
  assert.equal(await panel.getByLabel('観測日（UTC）', { exact: true }).count(), 0);
}

async function checkProvenance(panel, result, revision) {
  const { report, acquired_at, available_at } = result;
  assert.deepEqual([report.revision, report.period_start, report.period_end], [revision, first, third]);
  await panel.getByText(`${report.source_id} · 第${revision}版`, { exact: true }).waitFor();
  const shown = await panel.locator('time').evaluateAll(nodes => nodes.map(node => node.getAttribute('datetime')));
  assert.deepEqual(shown, [first, third, acquired_at, available_at], '観測期間または出典の日時が一致しません');
}

async function widthFits(page, panel) {
  assert.ok(await page.evaluate(() => innerWidth === 375 && document.documentElement.scrollWidth <= innerWidth),
    '375 px の画面からはみ出しました');
  assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth), '実績の表示が枠からはみ出しました');
}

// HTTP の応答は隔離サーバーから取得し、アプリに渡す瞬間だけを遅らせる。
async function holdNextReport(page) {
  await page.evaluate(path => {
    const original = Response.prototype.json;
    Response.prototype.json = async function () {
      const value = await original.call(this);
      if (new URL(this.url, location.href).pathname === path) {
        Response.prototype.json = original;
        await new Promise(resolve => { window.releaseFileReport = resolve; });
      }
      return value;
    };
  }, reportPath);
}

async function releaseReport(page) {
  await page.evaluate(async () => {
    window.releaseFileReport();
    delete window.releaseFileReport;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
}

async function recordFollowUp(page, draft, plan) {
  const desk = page.getByTestId('action-desk');
  assert.equal(await desk.getAttribute('data-artifact-id'), draft.artifact_id);
  assert.equal(await desk.getAttribute('data-revision'), String(draft.revision + 1));
  await desk.getByTestId('new-action').click();
  await desk.locator('#disposition').selectOption('accepted');
  await desk.locator('#action-note').fill(plan.performed);
  await desk.locator('#performed-at').fill('2025-02-01T10:00');
  await desk.locator('#review-at').fill('2025-02-08T10:00');
  await desk.getByTestId('save-action').click();
  const item = desk.getByTestId('action-item');
  await item.getByText(plan.performed, { exact: true }).waitFor();
  assert.equal(await item.getByTestId('outcome-event').count(), 0);
  await item.getByTestId('outcome-new').click();
  const form = item.getByTestId('outcome-form');
  await form.locator('[name="metric"]').selectOption('visits');
  await form.locator('[name="status"]').selectOption('final');
  for (const [name, value] of Object.entries({
    start: '2025-02-01T10:00', end: '2025-02-08T10:00', zone: '+09:00', value: '0', note: plan.observation,
  })) await form.locator('[name="' + name + '"]').fill(value);
  await form.getByTestId('outcome-save').click();
  const event = item.getByTestId('outcome-event');
  await event.getByText(plan.observation, { exact: true }).waitFor();
  assert.match(await event.innerText(), /確定/u);
  assert.match(await event.innerText(), /0\s*件/u);
}

const browser = await chromium.launch({
  executablePath: process.env.STRAIT_CHROMIUM, args: ['--disable-background-networking', '--no-proxy-server'],
});
try {
  const { origin, token, scope, draft, draft_body, plan } = await checkpoint('open');
  const context = await browser.newContext({ viewport: { width: 375, height: 812 }, timezoneId: 'Asia/Tokyo', serviceWorkers: 'block' });
  const reports = [];
  const unexpected = [];
  let revisions = 0;
  const followUp = [];
  await context.route('**/*', route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === origin) {
      if (request.method() === 'GET' && (url.pathname === '/' || url.pathname === '/favicon.ico'
        || url.pathname.startsWith('/assets/'))) return route.continue();
      if (request.method() === 'POST') {
        if (url.pathname === '/api/context'
          || (url.pathname === '/api/work' && request.postDataJSON().operation === 'read_work')) return route.continue();
        if (url.pathname === '/api/work' && request.postDataJSON().operation === 'save_draft') {
          const change = request.postDataJSON();
          if (change.target.mode === 'revise' && change.target.artifact_id === draft.artifact_id
            && change.target.revision === draft.revision && ++revisions === 1) return route.continue();
        }
        if (url.pathname === ['/api/action', '/api/outcome'][followUp.length]) {
          followUp.push(request.postDataJSON().operation);
          return route.continue();
        }
        if (url.pathname === reportPath) {
          reports.push(request.postDataJSON());
          return route.continue();
        }
      }
    }
    unexpected.push(request.method());
    return route.abort();
  });
  const page = await context.newPage();
  const errors = [];
  page.setDefaultTimeout(7500);
  page.on('pageerror', error => errors.push(error.name));
  try {
    await page.goto(origin + '/#token=' + token);
  } catch {
    throw new Error('試験用ページに接続できません');
  }

  const panel = page.getByRole('region', { name: 'ファイル取込の実績' });
  await panel.getByText('ここで見た実績は、原稿の引用元には追加されません。', { exact: true }).waitFor();
  const saved = page.locator(`[data-testid="saved-draft"][data-artifact-id="${draft.artifact_id}"][data-revision="${draft.revision}"]`);
  const article = page.locator('textarea#body');
  await panel.waitFor();
  await saved.click();
  assert.ok((await article.inputValue()) === draft_body, '保存した原稿を開けません');
  assert.ok(!new URL(page.url()).hash, '一時キーが画面 URL に残りました');
  await noReport(panel);
  assert.equal(reports.length, 0, '明示操作前に実績を照会しました');

  const medium = panel.getByRole('combobox', { name: '媒体', exact: true });
  const version = panel.getByRole('combobox', { name: '照会する版', exact: true });
  const revision = panel.getByLabel('版番号', { exact: true });
  const tomorrow = panel.getByRole('button', { name: '翌日', exact: true });
  const clicks = 'クリック数（総計）';
  const views = '表示回数（総計）';

  const latest = await readReport(page, panel, scope, 'search_console');
  await checkProvenance(panel, latest, 2);
  await countAt(panel, first, clicks, '6', '確定');
  await widthFits(page, panel);
  await tomorrow.click();
  await valueFor(observation(panel, second), clicks).getByText('欠測', { exact: true }).waitFor();
  await tomorrow.click();
  await observation(panel, third).getByText('この日付の行はありません。', { exact: true }).waitFor();
  assert.equal(reports.length, 1, '表示日の移動で再照会しました');

  await version.selectOption('specified');
  await revision.fill('1');
  await noReport(panel);
  const original = await readReport(page, panel, scope, 'search_console', 1);
  await checkProvenance(panel, original, 1);
  await countAt(panel, first, clicks, '9', '暫定');
  await valueFor(observation(panel, first), '架空,地域').getByText('4 件', { exact: true }).waitFor();
  await widthFits(page, panel);
  await tomorrow.click();
  await countAt(panel, second, clicks, '0', '暫定');
  await tomorrow.click();
  await valueFor(observation(panel, third), clicks).getByText('欠測', { exact: true }).waitFor();

  await observation(panel, third).getByText('𠮷'.repeat(256), { exact: true }).waitFor();
  await widthFits(page, panel);

  await panel.getByTestId('file-comparison-toggle').click();
  const terms = panel.getByTestId('file-comparison-details');
  await terms.getByRole('button', { name: /架空,地域/ }).click();
  await terms.getByText('4 件（暫定）', { exact: true }).waitFor();
  await terms.getByText('明細行なし', { exact: true }).waitFor();
  await panel.getByTestId('file-comparison-after-end').fill(third);
  await panel.getByTestId('file-comparison-after-start').fill(third);
  await terms.getByRole('searchbox', { name: '検索語で絞り込む' }).fill('𠮷');
  await terms.getByRole('button', { name: /𠮷/ }).click();
  await terms.getByText('欠測', { exact: true }).waitFor();
  await widthFits(page, panel);

  const edited = draft_body + '（確認中）';
  await article.fill(edited);
  await Promise.all([
    page.waitForResponse(response => new URL(response.url()).pathname === '/api/work'),
    page.locator('#refresh').click(),
  ]);
  await article.waitFor();
  assert.equal(await article.inputValue(), edited);
  assert.equal(await version.inputValue(), 'specified');
  assert.equal(await revision.inputValue(), '1');
  await noReport(panel);
  assert.equal(reports.length, 2, '仕事の再読で自動照会しました');

  await holdNextReport(page);
  const held = await readReport(page, panel, scope, 'search_console', 1);
  assert.equal(held.report.revision, 1);
  await page.waitForFunction(() => typeof window.releaseFileReport === 'function');
  await noReport(panel);
  await medium.selectOption('ga4');
  await version.selectOption('latest');
  await noReport(panel);
  const ga4 = await readReport(page, panel, scope, 'ga4');
  await checkProvenance(panel, ga4, 1);
  await countAt(panel, first, views, '12', '確定');
  await panel.getByTestId('file-comparison-toggle').click();
  await panel.getByTestId('file-comparison-views').getByText('−12 件', { exact: true }).waitFor();
  assert.equal(await panel.getByTestId('file-comparison-ctr').count(), 0);
  await releaseReport(page);
  await savePageDetails(page, panel, scope, ga4.available_at);
  await countAt(panel, first, views, '12', '確定');
  assert.equal(await panel.getByText(clicks, { exact: true }).count(), 0, '切替前の検索実績が復活しました');
  await widthFits(page, panel);

  await tomorrow.click();
  await countAt(panel, second, views, '0', '確定');
  await tomorrow.click();
  await countAt(panel, third, views, '9,223,372,036,854,775,807', '確定');
  await widthFits(page, panel);

  await version.selectOption('specified');
  await revision.fill('1');
  await readReport(page, panel, scope, 'ga4', 1);
  await countAt(panel, first, views, '12', '確定');
  for (const field of ['theme', 'rationale', 'metric']) await page.locator('#' + field).fill(plan[field]);
  await page.getByTestId('save-draft').click();
  await page.locator(`[data-testid="saved-draft"][data-artifact-id="${draft.artifact_id}"][data-revision="${draft.revision + 1}"]`).waitFor();
  assert.equal(revisions, 1);
  assert.equal(await article.inputValue(), edited);
  assert.equal(await medium.inputValue(), 'ga4');
  assert.equal(await version.inputValue(), 'specified');
  assert.equal(await revision.inputValue(), '1');
  await noReport(panel);
  assert.equal(reports.length, 7, '原稿保存で自動照会しました');

  await medium.selectOption('search_console');
  await version.selectOption('latest');
  await noReport(panel);
  await readReport(page, panel, scope, 'search_console');
  await countAt(panel, first, clicks, '6', '確定');
  await panel.getByTestId('file-comparison-toggle').click();
  await panel.getByTestId('file-comparison-clicks').getByText('保留（欠測）', { exact: true }).waitFor();
  assert.equal(await panel.locator('.file-comparison-track').count(), 0);
  await checkpoint('before-extra-revoke');
  await checkpoint('extra-revoked');
  await readReport(page, panel, scope, 'search_console', undefined, 'unavailable');
  await panel.getByText('実績を表示できません。', { exact: true }).waitFor();
  await noReport(panel);
  assert.ok(await saved.isVisible());
  assert.equal(await article.inputValue(), edited, '実績だけの撤回で改訂した原稿が消えました');

  await medium.selectOption('ga4');
  const checks = reports.length;
  assert.deepEqual(followUp, []);
  await recordFollowUp(page, draft, plan);
  assert.deepEqual(followUp, ['record_action', 'record_outcome']);
  assert.equal(reports.length, checks, '施策や結果の記録で実績を自動照会しました');
  await noReport(panel);
  await readReport(page, panel, scope, 'ga4');
  await countAt(panel, first, views, '12', '確定');
  await checkpoint('before-work-revoke');
  await checkpoint('work-revoked');
  await readReport(page, panel, scope, 'ga4', undefined, 'denied');
  await page.getByRole('heading', { name: 'この仕事を開けません' }).waitFor();
  assert.equal(await panel.count(), 0);
  assert.equal(await page.getByTestId('saved-draft').count(), 0);
  assert.equal(await article.count(), 0);
  assert.equal(reports.length, 11, '実績の照会回数が一致しません');
  assert.deepEqual(unexpected, [], '許可したローカル操作以外のブラウザー要求がありました');
  assert.deepEqual(errors, [], 'ブラウザーで例外が発生しました');
  await context.close();
} finally {
  await browser.close();
  process.stdin.destroy();
}

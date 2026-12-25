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

async function readReport(page, panel, scope, medium, revision, error, button = '実績を照会') {
  const [response] = await Promise.all([
    page.waitForResponse(response => response.request().method() === 'POST' && new URL(response.url()).pathname === reportPath),
    panel.getByRole('button', { name: button, exact: true }).click(),
  ]);
  return checkReportResponse(response, scope, medium, revision, error);
}

async function checkReportResponse(response, scope, medium, revision, error) {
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

function compareReports(page, panel, scope, medium, revision) {
  const latest = page.waitForResponse(response => {
    const request = response.request();
    if (request.method() !== 'POST' || new URL(response.url()).pathname !== reportPath) return false;
    const query = request.postDataJSON();
    return query.medium === medium && !Object.hasOwn(query, 'revision');
  });
  return Promise.all([
    readReport(page, panel, scope, medium, revision, undefined, '最新版と比較'),
    latest.then(response => checkReportResponse(response, scope, medium)),
  ]);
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
  assert.equal(await panel.getByTestId('file-revisions').count(), 0);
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

async function checkSearchImpressions(page, panel, scope, source, reports) {
  const medium = 'search_console';
  const original = await readReport(page, panel, scope, medium);
  await checkProvenance(panel, original, 1);
  assert.equal(original.report.source_id, source);
  assert.equal(original.acquired_at, '2020-01-06T00:00:00.000000Z');
  await checkpoint('before-search-impressions-correction');
  await checkpoint('search-impressions-corrected');

  await panel.getByRole('combobox', { name: '照会する版', exact: true }).selectOption('specified');
  await panel.getByLabel('版番号', { exact: true }).fill('1');
  const [specified, latest] = await compareReports(page, panel, scope, medium, 1);
  assert.deepEqual(specified, original, '旧版再送後に第1版の内容または日時が変わりました');
  const { days: originalDays, ...originalSource } = original.report;
  const { days: latestDays, ...latestSource } = latest.report;
  assert.deepEqual(latestSource, { ...originalSource, revision: 2 });
  const dailyCounts = days => days.map(({ day, total, impressions, details }) =>
    [day, total.value, impressions.value, total.finality, impressions.finality, details.length]);
  assert.deepEqual(dailyCounts(originalDays), [
    [first, '2', '9223372036854775807', 'final', 'final', 0],
    [second, '0', '0', 'final', 'final', 0],
    [third, '1', '2', 'final', 'final', 0],
  ]);
  assert.deepEqual(dailyCounts(latestDays), [
    [first, '4', '9223372036854775806', 'final', 'final', 0],
    [second, '0', '1', 'final', 'final', 0],
    [third, '1', '2', 'final', 'final', 0],
  ]);
  assert.equal(latest.acquired_at, '2020-01-07T00:00:00.000000Z');
  assert.ok(latest.available_at > original.available_at);

  const comparison = panel.getByTestId('file-revisions');
  const date = comparison.getByRole('combobox', { name: '変更日（UTC）' });
  await comparison.getByText(source, { exact: true }).waitFor();
  await comparison.getByText('指定版 · 第1版', { exact: true }).waitFor();
  await comparison.getByText('最新版 · 第2版', { exact: true }).waitFor();
  assert.deepEqual(await comparison.locator('time').evaluateAll(nodes => nodes.map(node => node.dateTime)),
    [first, third, specified.acquired_at, specified.available_at, latest.acquired_at, latest.available_at]);
  assert.deepEqual(await date.locator('option').allTextContents(), [first, second]);
  const cells = () => comparison.getByRole('group').locator('dd').allTextContents();
  assert.deepEqual(await cells(), [
    '2 件 確定', '4 件 確定', '+2 件',
    '9,223,372,036,854,775,807 件 確定', '9,223,372,036,854,775,806 件 確定', '-1 件',
  ]);
  await comparison.getByRole('button', { name: '総計 1 日', exact: true }).click();
  assert.deepEqual(await date.locator('option').allTextContents(), [first]);
  await comparison.getByRole('button', { name: '検索の表示回数 2 日', exact: true }).click();
  await date.selectOption(second);
  assert.deepEqual(await cells(), [
    '0 件 確定', '0 件 確定', '0 件',
    '0 件 確定', '1 件 確定', '+1 件',
  ]);
  await widthFits(page, panel);
  const request = { operation: 'read_file_report', scope, medium };
  assert.deepEqual(reports, [request, { ...request, revision: 1 }, request]);
}

// HTTP の応答は隔離サーバーから取得し、アプリに渡す瞬間だけを遅らせる。
async function holdNextReport(page, skip = 0) {
  await page.evaluate(([path, remaining]) => {
    const original = Response.prototype.json;
    Response.prototype.json = async function () {
      const value = await original.call(this);
      if (new URL(this.url, location.href).pathname === path && remaining-- === 0) {
        Response.prototype.json = original;
        await new Promise(resolve => { window.releaseFileReport = resolve; });
      }
      return value;
    };
  }, [reportPath, skip]);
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

async function checkFileReport(browser) {
  const { origin, token, scope, draft, draft_body, plan, search_impressions } = await checkpoint('open');
  const context = await browser.newContext({ viewport: { width: 375, height: 812 }, timezoneId: 'Asia/Tokyo', serviceWorkers: 'block' });
  const reports = [];
  let failLatest = false;
  let volumeDays;
  const unexpected = [];
  let revisions = 0;
  const followUp = [];
  await context.route('**/*', async route => {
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
          if (draft && change.target.mode === 'revise' && change.target.artifact_id === draft.artifact_id
            && change.target.revision === draft.revision && ++revisions === 1) return route.continue();
        }
        if (draft && url.pathname === ['/api/action', '/api/outcome'][followUp.length]) {
          followUp.push(request.postDataJSON().operation);
          return route.continue();
        }
        if (url.pathname === reportPath) {
          const query = request.postDataJSON();
          reports.push(query);
          if (query.medium !== 'search_console') return route.continue();
          const specified = Object.hasOwn(query, 'revision');
          if (failLatest && !specified) {
            failLatest = false;
            return route.abort();
          }
          if (volumeDays) {
            // 1万件でのページ送りを確認する間だけ、実 HTTP の日別明細を差し替える。
            const response = await route.fetch();
            const json = await response.json();
            assert.equal(json.status, 'ok');
            json.result.report.days = volumeDays[specified ? 0 : 1];
            return route.fulfill({ response, json });
          }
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
  if (search_impressions) {
    await checkSearchImpressions(page, panel, scope, search_impressions, reports);
    assert.deepEqual(unexpected, [], '許可したローカル操作以外のブラウザー要求がありました');
    assert.deepEqual(errors, [], 'ブラウザーで例外が発生しました');
    await context.close();
    return;
  }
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
  const compare = panel.getByRole('button', { name: '最新版と比較', exact: true });
  const comparison = panel.getByTestId('file-revisions');
  assert.equal(await compare.count(), 0);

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

  await compare.click();
  const date = comparison.getByRole('combobox', { name: '変更日（UTC）' });
  await date.waitFor();
  const search = { operation: 'read_file_report', scope, medium: 'search_console' };
  assert.deepEqual(reports.slice(2), [{ ...search, revision: 1 }, search]);
  assert.equal(await panel.getByTestId('file-comparison').count(), 0);
  assert.equal(await panel.getByTestId('period-export').count(), 0);
  assert.deepEqual(await comparison.locator('time').evaluateAll(nodes => nodes.map(node => node.dateTime)),
    [first, third, original.acquired_at, original.available_at, latest.acquired_at, latest.available_at]);
  assert.deepEqual(await date.locator('option').allTextContents(), [first, second, third]);
  const cells = () => comparison.getByRole('group').locator('dd').allTextContents();
  const selectDetail = label => comparison.getByRole('button', { name: `${label} の訂正日を表示`, exact: true });
  const allDetails = comparison.getByRole('button', { name: '全明細に戻る', exact: true });
  const shownDetails = () => comparison.locator('.file-revision-detail');
  const detailCells = () => shownDetails().locator('dd').allTextContents();
  const firstValues = [
    '9 件 暫定', '6 件 確定', '保留（指定版：暫定）',
    '4 件 暫定', '明細行なし', '保留（指定版：暫定、最新版：明細行なし）',
  ];
  const removedDayValues = ['欠測', '日付の行なし', '保留（指定版：欠測、最新版：日付の行なし）'];
  assert.deepEqual(await cells(), firstValues);
  await comparison.getByText('架空,地域', { exact: true }).waitFor();
  await date.selectOption({ label: second });
  assert.deepEqual(await cells(), ['0 件 暫定', '欠測', '保留（指定版：暫定、最新版：欠測）']);
  await date.selectOption({ label: third });
  assert.deepEqual(await cells(), [...removedDayValues, ...removedDayValues]);
  await comparison.getByText('𠮷'.repeat(256), { exact: true }).waitFor();
  await widthFits(page, panel);

  const filter = name => comparison.getByRole('button', { name, exact: true });
  const all = filter('全変更日 3 日');
  const totals = filter('総計 3 日');
  const details = filter('明細 2 日');
  const impressions = filter('検索の表示回数 0 日');
  assert.equal(await all.getAttribute('aria-pressed'), 'true');
  await details.click();
  assert.equal(await details.getAttribute('aria-pressed'), 'true');
  assert.equal(await all.getAttribute('aria-pressed'), 'false');
  assert.deepEqual(await date.locator('option').allTextContents(), [first, third]);
  assert.equal(await date.inputValue(), third, '絞り込みで同じ日の位置が変わりました');
  assert.deepEqual(await cells(), [...removedDayValues, ...removedDayValues]);
  await totals.click();
  assert.equal(await date.inputValue(), third);
  await date.selectOption({ label: second });
  await details.click();
  assert.equal(await date.inputValue(), first, '選択日が該当しない場合は先頭の日を表示します');
  assert.deepEqual(await cells(), firstValues);
  await date.selectOption({ label: third });
  await impressions.click();
  await comparison.getByText('検索の表示回数に変更があった日はありません。').waitFor();
  assert.equal(await date.count(), 0);
  assert.deepEqual(await cells(), []);
  await all.click();
  assert.equal(await date.inputValue(), first);
  assert.deepEqual(await date.locator('option').allTextContents(), [first, second, third]);
  await details.click();
  await selectDetail('架空,地域').click();
  assert.deepEqual(await date.locator('option').allTextContents(), [first]);
  assert.deepEqual(await cells(), firstValues);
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
  assert.equal(reports.length, 4, '変更日選択や仕事の再読で自動照会しました');

  const confirmed = value => ({ value, finality: 'final' });
  const labels = Array.from({ length: 10_000 }, (_, i) => '架空の検索語' + String(i + 1).padStart(5, '0'));
  volumeDays = ['0', '1'].map(value => [{
    day: first, total: confirmed('10000'), impressions: null,
    details: labels.map(label => ({ label, cell: confirmed(value) })),
  }]);
  await compare.click();
  const nextDetail = comparison.getByRole('button', { name: '次の明細', exact: true });
  await nextDetail.waitFor();
  assert.equal(await shownDetails().count(), 20);
  await comparison.getByText(labels[0], { exact: true }).waitFor();
  await nextDetail.click();
  await selectDetail(labels[20]).waitFor();
  assert.equal(await shownDetails().count(), 20);
  await comparison.getByRole('button', { name: '前の明細', exact: true }).click();
  await comparison.getByText(labels[0], { exact: true }).waitFor();
  assert.deepEqual(reports.slice(4), [{ ...search, revision: 1 }, search]);
  await widthFits(page, panel);
  volumeDays = undefined;

  await holdNextReport(page, 1);
  await compare.click();
  await page.waitForFunction(() => typeof window.releaseFileReport === 'function');
  await noReport(panel);
  await revision.fill('2');
  await compare.click();
  await comparison.getByText('指定版が最新版です。').waitFor();
  await releaseReport(page);
  await comparison.getByText('指定版が最新版です。').waitFor();
  assert.equal(await date.count(), 0, '遅れて届いた旧版の変更が表示されました');
  assert.equal(await details.count(), 0);
  failLatest = true;
  await compare.click();
  await panel.getByText('実績を表示できません。', { exact: true }).waitFor();
  assert.equal(failLatest, false);
  await noReport(panel);
  await revision.fill('1');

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
  assert.equal(reports.length, 17, '原稿保存で自動照会しました');

  await medium.selectOption('search_console');
  await version.selectOption('latest');
  await noReport(panel);
  await readReport(page, panel, scope, 'search_console');
  await countAt(panel, first, clicks, '6', '確定');
  await panel.getByTestId('file-comparison-toggle').click();
  await panel.getByTestId('file-comparison-clicks').getByText('保留（欠測）', { exact: true }).waitFor();
  assert.equal(await panel.locator('.file-comparison-track').count(), 0);
  await version.selectOption('specified');
  await compare.click();
  await date.waitFor();
  assert.equal(await all.getAttribute('aria-pressed'), 'true');
  await details.click();
  await date.selectOption({ label: third });
  const tracked = '𠮷'.repeat(256);
  const similar = '𠮷'.repeat(255);
  await selectDetail(tracked).click();
  await allDetails.waitFor();
  const beforeSearchTerms = reports.length;
  await checkpoint('before-search-terms-first');
  await checkpoint('search-terms-first');
  await version.selectOption('latest');
  const termsBefore = await readReport(page, panel, scope, 'search_console');
  await checkProvenance(panel, termsBefore, 3);
  assert.equal(termsBefore.report.source_id, latest.report.source_id);
  assert.equal(termsBefore.acquired_at, '2020-01-06T00:00:00.000000Z');
  await checkpoint('before-search-terms-correction');
  await checkpoint('search-terms-corrected');

  await version.selectOption('specified');
  await revision.fill('3');
  const [termsSpecified, termsLatest] = await compareReports(page, panel, scope, 'search_console', 3);
  assert.deepEqual(termsSpecified, termsBefore, '旧版再送後に第3版の内容または日時が変わりました');
  const { days: termsBeforeDays, ...termsBeforeSource } = termsBefore.report;
  const { days: termsLatestDays, ...termsLatestSource } = termsLatest.report;
  assert.deepEqual(termsLatestSource, { ...termsBeforeSource, revision: 4 });
  const termCounts = days => days.map(({ day, total, impressions, details }) => [
    day, total, impressions, details.map(({ label, cell }) => [label, cell]),
  ]);
  assert.deepEqual(termCounts(termsBeforeDays), [
    [first, confirmed('9223372036854775807'), null, [[tracked, confirmed('9223372036854775807')]]],
    [second, confirmed('1'), null, [[similar, confirmed('0')]]],
    [third, confirmed('0'), null, []],
  ]);
  assert.deepEqual(termCounts(termsLatestDays), [
    [first, confirmed('0'), null, [[tracked, confirmed('0')]]],
    [second, confirmed('1'), null, [[similar, confirmed('1')]]],
    [third, confirmed('0'), null, [[tracked, confirmed('0')]]],
  ]);
  assert.equal(termsLatest.acquired_at, '2020-01-07T00:00:00.000000Z');
  assert.ok(termsLatest.available_at > termsBefore.available_at);
  await comparison.getByText(termsBefore.report.source_id, { exact: true }).waitFor();
  await comparison.getByText('指定版 · 第3版', { exact: true }).waitFor();
  await comparison.getByText('最新版 · 第4版', { exact: true }).waitFor();
  assert.deepEqual(await comparison.locator('time').evaluateAll(nodes => nodes.map(node => node.dateTime)),
    [first, third, termsBefore.acquired_at, termsBefore.available_at, termsLatest.acquired_at, termsLatest.available_at]);
  assert.deepEqual(await date.locator('option').allTextContents(), [first, second, third]);
  await selectDetail(tracked).click();
  assert.equal(await date.evaluate(node => node === document.activeElement), true);
  assert.deepEqual(await date.locator('option').allTextContents(), [first, third]);
  assert.deepEqual(await cells(), [
    '9,223,372,036,854,775,807 件 確定', '0 件 確定', '-9,223,372,036,854,775,807 件',
    '9,223,372,036,854,775,807 件 確定', '0 件 確定', '-9,223,372,036,854,775,807 件',
  ]);
  await widthFits(page, panel);
  await date.selectOption(third);
  assert.deepEqual(await cells(), [
    '0 件 確定', '0 件 確定', '0 件', '明細行なし', '0 件 確定', '保留（指定版：明細行なし）',
  ]);
  await allDetails.click();
  assert.equal(await date.inputValue(), third);
  assert.deepEqual(await date.locator('option').allTextContents(), [first, second, third]);
  await date.selectOption(second);
  await selectDetail(similar).click();
  assert.deepEqual(await date.locator('option').allTextContents(), [second]);
  assert.deepEqual(await detailCells(), ['0 件 確定', '1 件 確定', '+1 件']);
  assert.deepEqual(reports.slice(beforeSearchTerms), [search, { ...search, revision: 3 }, search]);

  await holdNextReport(page);
  await compare.click();
  await page.waitForFunction(() => typeof window.releaseFileReport === 'function');
  await noReport(panel);
  await checkpoint('before-extra-revoke');
  await checkpoint('extra-revoked');
  await releaseReport(page);
  await panel.getByText('実績を表示できません。', { exact: true }).waitFor();
  await noReport(panel);
  await revision.fill('1');
  await version.selectOption('latest');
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
  const ga4Before = await readReport(page, panel, scope, 'ga4');
  await countAt(panel, first, views, '12', '確定');
  await version.selectOption('specified');
  const ga4Request = { ...search, medium: 'ga4' };
  const beforeGa4Compare = reports.length;
  assert.deepEqual(await compareReports(page, panel, scope, 'ga4', 1), [ga4Before, ga4Before]);
  await comparison.getByText('指定版が最新版です。', { exact: true }).waitFor();
  assert.equal(await allDetails.count(), 0);
  assert.equal(await date.count(), 0);
  await checkpoint('before-ga4-correction');
  await checkpoint('ga4-corrected');

  const [ga4Specified, ga4Corrected] = await compareReports(page, panel, scope, 'ga4', 1);
  assert.deepEqual(ga4Specified, ga4Before, '再送後に第1版の内容または日時が変わりました');
  const { days: correctedDays, ...correctedSource } = ga4Corrected.report;
  const { days: firstDays, ...firstSource } = ga4Before.report;
  assert.deepEqual(correctedSource, { ...firstSource, revision: 2 });
  assert.deepEqual(correctedDays.map(({ day, total }) => [day, total]),
    firstDays.map(({ day, total }) => [day, total]));
  assert.equal(ga4Corrected.acquired_at, '2020-01-05T00:00:00.000000Z');
  assert.ok(ga4Corrected.available_at > ga4Before.available_at);
  await comparison.getByText(ga4Before.report.source_id, { exact: true }).waitFor();
  await comparison.getByText('指定版 · 第1版', { exact: true }).waitFor();
  await comparison.getByText('最新版 · 第2版', { exact: true }).waitFor();
  assert.deepEqual(await comparison.locator('time').evaluateAll(nodes => nodes.map(node => node.dateTime)),
    [first, third, ga4Before.acquired_at, ga4Before.available_at, ga4Corrected.acquired_at, ga4Corrected.available_at]);
  await selectDetail('/page-2').click();
  await comparison.getByRole('heading', { name: 'ページ別の明細 · 変更 1 件' }).waitFor();
  assert.deepEqual(await date.locator('option').allTextContents(), [first, third]);
  assert.deepEqual(await detailCells(), ['0 件 確定', '1 件 確定', '+1 件']);
  await date.selectOption(third);
  assert.deepEqual(await cells(), [
    '9,223,372,036,854,775,807 件 確定', '9,223,372,036,854,775,807 件 確定', '0 件',
    '明細行なし', '欠測', '保留（指定版：明細行なし、最新版：欠測）',
  ]);
  await widthFits(page, panel);
  await allDetails.click();
  await date.selectOption(second);
  await comparison.getByText('/page-20', { exact: true }).waitFor();
  assert.deepEqual(await cells(), [
    '0 件 確定', '0 件 確定', '0 件',
    '明細行なし', '0 件 確定', '保留（指定版：明細行なし）',
  ]);
  assert.deepEqual(reports.slice(beforeGa4Compare), [
    { ...ga4Request, revision: 1 }, ga4Request, { ...ga4Request, revision: 1 }, ga4Request,
  ]);
  await checkpoint('before-work-revoke');
  await checkpoint('work-revoked');
  await readReport(page, panel, scope, 'ga4', 1, 'denied', '最新版と比較');
  await page.getByRole('heading', { name: 'この仕事を開けません' }).waitFor();
  assert.equal(await panel.count(), 0);
  assert.equal(await page.getByTestId('saved-draft').count(), 0);
  assert.equal(await article.count(), 0);
  assert.equal(reports.length, 32, '実績の照会回数が一致しません');
  assert.deepEqual(unexpected, [], '許可したローカル操作以外のブラウザー要求がありました');
  assert.deepEqual(errors, [], 'ブラウザーで例外が発生しました');
  await context.close();
}

const browser = await chromium.launch({
  executablePath: process.env.STRAIT_CHROMIUM, args: ['--disable-background-networking', '--no-proxy-server'],
});
try {
  await checkFileReport(browser);
} finally {
  await browser.close();
  process.stdin.destroy();
}

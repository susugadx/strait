// 一時キーは Python から標準入力で受け取り、ファイルやログに残さない。
import assert from 'node:assert/strict';
import { createInterface } from 'node:readline';
import { createRequire } from 'node:module';

const { chromium } = createRequire(import.meta.url)(process.env.STRAIT_PLAYWRIGHT ?? 'playwright-core');
const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
async function checkpoint(event) {
  console.log(event);
  const { value, done } = await input.next();
  if (done) throw new Error('試験用サーバーが停止しました');
  return JSON.parse(value);
}

const article = {
  theme: '予約前のよくある質問',
  rationale: '架空の相談メモに所要時間と日程変更についての質問がある。',
  demand_hypothesis: '予約前の疑問をまとめると予約の判断に役立つ可能性がある。検索需要は未検証。',
  headline: '予約の所要時間と日程変更について',
  body: '所要時間と日程変更の手順を案内する。',
  metric: '公開後7日間の記事への流入を確認する。現在は未計測。',
};
const report = {
  body: '送信完了イベントと受付件数の両方が減った。',
  uncertainties: '減少の原因は分からない。',
  next_steps: '受付台帳と計測の対象範囲を確認する。',
};
const writes = [];
const publicationWrites = [];
const unexpectedRequests = [];
const errors = [];
let lostResponses = 0;
let nextPublicationPost;

const browser = await chromium.launch({ executablePath: process.env.STRAIT_CHROMIUM });

async function open(width, session, loseFirstSave) {
  const { origin, token } = session;
  const context = await browser.newContext({
    viewport: { width, height: width === 375 ? 812 : 960 }, serviceWorkers: 'block', timezoneId: 'UTC',
  });
  const page = await context.newPage();
  page.setDefaultTimeout(7500);
  page.on('pageerror', error => errors.push(error.name));
  await context.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) {
      unexpectedRequests.push(request.resourceType());
      return route.abort();
    }
    if (request.method() === 'GET' && (url.pathname === '/' || url.pathname === '/favicon.ico' || url.pathname.startsWith('/assets/'))) {
      return route.continue();
    }
    if (request.method() === 'POST' && url.pathname === '/api/context') return route.continue();
    if (request.method() === 'POST' && url.pathname === '/api/work') {
      const body = request.postDataJSON();
      if (body.operation === 'read_work') return route.continue();
      if (body.operation === 'save_draft') {
        writes.push(body);
        if (loseFirstSave) {
          // 保存を確定させ、ブラウザーに返す応答だけを遮断する。
          loseFirstSave = false;
          const response = await route.fetch({ maxRedirects: 0 });
          assert.equal(response.ok(), true);
          assert.equal((await response.json()).status, 'ok');
          lostResponses += 1;
          return route.abort();
        }
        return route.continue();
      }
    }
    if (nextPublicationPost && session.purpose === 'acquisition' && request.method() === 'POST'
      && url.pathname === nextPublicationPost.path) {
      const body = request.postDataJSON();
      if (Object.entries(nextPublicationPost.fields).every(([key, value]) => body?.[key] === value)) {
        nextPublicationPost = undefined;
        publicationWrites.push(body.operation);
        return route.continue();
      }
    }
    unexpectedRequests.push(request.method());
    return route.abort();
  });
  try {
    await page.goto(origin + '/#token=' + token);
  } catch {
    throw new Error('試験用ページに接続できません');
  }
  return page;
}

async function widthFits(page) {
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
}

function saved(page, kind, revision, id) {
  const version = `[data-testid="saved-draft"][data-kind="${kind}"][data-revision="${revision}"]`;
  return page.locator(id ? `${version}[data-artifact-id="${id}"]` : version);
}

async function save(page, confirmation) {
  await page.getByTestId('save-draft').press('Enter');
  await confirmation.waitFor();
  await page.locator('#editor:focus').waitFor();
}

async function fill(page, fields) {
  for (const [name, value] of Object.entries(fields)) await page.locator(`#${name}`).fill(value);
}

async function checkFields(page, fields) {
  for (const [name, value] of Object.entries(fields)) {
    assert.equal(await page.locator(`#${name}`).inputValue(), value);
  }
}

async function showEvidence(page, ref, note) {
  const comparison = page.locator('#comparison');
  const collapsed = comparison.locator('.report-sources:not([open]) summary');
  if (await collapsed.count()) await collapsed.click();
  const evidence = comparison.locator(`[data-testid="evidence"][data-source-id="${ref.source_id}"][data-revision="${ref.revision}"]`);
  await evidence.waitFor();
  if (note) await evidence.getByText(note, { exact: true }).waitFor();
}

async function checkReport(page, receptions) {
  const comparison = page.locator('#comparison');
  const rows = comparison.getByTestId('comparison-table').locator('tbody tr');
  await rows.nth(1).getByText(`${receptions} 件`, { exact: true }).waitFor();
  assert.deepEqual(await rows.nth(0).getByRole('cell').allTextContents(), ['20 件', '10 件', '減少']);
  assert.deepEqual(await rows.nth(1).getByRole('cell').allTextContents(), ['8 件', `${receptions} 件`, '減少']);
  await comparison.getByTestId('assessment').getByText('原因は未確定です。', { exact: false }).waitFor();
}

async function verifyTabOrder(page) {
  const comparison = page.locator('#comparison');
  const editor = page.locator('#editor');
  const savedDrafts = page.locator('#saved-drafts');
  await savedDrafts.getByTestId('saved-draft').first().waitFor();
  const positions = await Promise.all([comparison, editor, savedDrafts].map(section =>
    section.evaluate(node => node.getBoundingClientRect().top)));
  assert.ok(positions[0] < positions[1] && positions[1] < positions[2]);
  await comparison.focus();
  for (let i = 0; i < 12; i++) {
    await page.keyboard.press('Tab');
    if (!await comparison.evaluate(node => node.contains(document.activeElement))) break;
  }
  assert.ok(await editor.evaluate(node => node.contains(document.activeElement)));
  await page.getByTestId('save-draft').focus();
  await page.keyboard.press('Tab');
  assert.ok(await savedDrafts.evaluate(node => node.contains(document.activeElement)));
}

async function refreshFromKeyboard(page) {
  const refresh = page.getByRole('button', { name: '最新を読み込む' });
  await refresh.focus();
  const read = page.waitForResponse(response =>
    new URL(response.url()).pathname === '/api/work' && response.request().postDataJSON().operation === 'read_work');
  await page.keyboard.press('Enter');
  assert.ok((await read).ok());
  await page.locator('#refresh:enabled:focus').waitFor();
}

async function reviseArticle(page, session) {
  const original = saved(page, 'article', 1, session.original);
  await original.click();
  await checkFields(page, article);
  await showEvidence(page, session.old_source, session.old_note);

  for (const [kind, fields] of [
    ['social', { body: '予約前の質問にお答えする記事を案内する。', metric: '投稿から記事への流入を確認する。' }],
    ['site', { body: '予約ページに記事への案内を加える。', metric: '予約ページから記事への流入を確認する。' }],
  ]) {
    await original.click();
    await page.getByTestId(`new-${kind}`).click();
    await fill(page, fields);
    await save(page, saved(page, kind, 1));
    await saved(page, kind, 1).click();
    await checkFields(page, fields);
  }

  await original.click();
  await page.getByTestId('apply-latest').click();
  await showEvidence(page, session.new_source, session.new_note);
  const picker = page.locator('.memo-picker');
  await picker.locator('summary').click();
  const old = picker.getByRole('checkbox', { name: /第 1 版/ });
  const latest = picker.getByRole('checkbox', { name: /第 2 版/ });
  await old.check();
  await latest.uncheck();
  assert.equal(await old.isDisabled(), true);
  await showEvidence(page, session.old_source, session.old_note);
  await latest.check();
  await old.uncheck();
  await old.check();
  await picker.locator('summary').click();
  await refreshFromKeyboard(page);
  await showEvidence(page, session.old_source, session.old_note);
  await showEvidence(page, session.new_source, session.new_note);
  const changes = { headline: '予約を変更する前に確認すること', body: '訂正された相談メモを見て日程変更の案内を改訂する。' };
  await fill(page, changes);
  const revised = saved(page, 'article', 2, session.original);
  await save(page, revised);

  for (const kind of ['social', 'site']) {
    await saved(page, kind, 1).click();
    const mentioned = page.getByTestId('mentioned-article');
    await mentioned.getByText(article.headline, { exact: true }).waitFor();
    assert.equal(await mentioned.getAttribute('data-artifact-id'), session.original);
    assert.equal(await mentioned.getAttribute('data-revision'), '1');
    await mentioned.getByRole('button', { name: '元記事を開く' }).click();
    await checkFields(page, article);
    await showEvidence(page, session.old_source, session.old_note);
  }
  await revised.click();
  await checkFields(page, { ...article, ...changes });
  await showEvidence(page, session.new_source, session.new_note);
  await showEvidence(page, session.old_source, session.old_note);
  assert.deepEqual(await page.getByTestId('evidence').evaluateAll(items => items.map(item => item.dataset.revision)), ['2', '1']);
}

async function showObservationEvidence(version, { outcome_id, source_id, source_revision }) {
  await version.getByText('2025/02/01 10:00 〜 2025/02/08 10:00 未満（UTC+09:00）', { exact: true }).waitFor();
  await version.getByText(`観測ID ${outcome_id}`, { exact: true }).waitFor();
  await version.getByText(`申告資料 ${source_id} · 第 ${source_revision} 版`, { exact: true }).waitFor();
}

async function recordPublication(page, kind, { artifact_id, revision, note, performed_at, review_at }) {
  await saved(page, kind, revision, artifact_id).click();
  const desk = page.locator(`[data-testid="action-desk"][data-artifact-id="${artifact_id}"][data-revision="${revision}"]`);
  await desk.getByTestId('new-action').click();
  await desk.locator('#disposition').selectOption('accepted');
  await desk.locator('#action-note').fill(note);
  await desk.locator('#performed-at').fill(performed_at);
  await desk.locator('#review-at').fill(review_at);
  nextPublicationPost = {
    path: '/api/action', fields: { operation: 'record_action', artifact_id, revision, note, disposition: 'accepted' },
  };
  await desk.getByTestId('save-action').click();
  const published = desk.getByTestId('action-item');
  await published.getByTestId('action-state').filter({ hasText: /^実施済み$/u }).waitFor();
  await published.getByText(note, { exact: true }).waitFor();
  await published.getByText('この施策の結果はまだ記録されていません。', { exact: true }).waitFor();
  return desk;
}

async function recordSocialPublication(page, session) {
  const social = await checkpoint('record-social-action');
  await refreshFromKeyboard(page);
  const desk = await recordPublication(page, 'social', social);
  await checkpoint('social-action-recorded');

  const revised = await checkpoint('record-revised-article');
  const otherDesk = await recordPublication(page, 'article', revised);
  await checkpoint('revised-article-recorded');

  const { action_id, implementation_id, other_action_id, period, pending_note, measured_note } =
    await checkpoint('observe-publication');
  const selected = saved(page, 'social', social.revision, social.artifact_id);
  await selected.click();
  const item = desk.locator(`[data-testid="action-item"][data-action-id="${action_id}"]`);
  await item.getByTestId('outcome-new').click();
  const form = item.getByTestId('outcome-form');
  await form.locator('[name="metric"]').selectOption('visits');
  await form.locator('[name="status"]').selectOption('not_collected');
  await form.locator('[name="start"]').fill(period.start_at.slice(0, 16));
  await form.locator('[name="end"]').fill(period.end_at.slice(0, 16));
  await form.locator('[name="zone"]').fill(period.time_zone);
  await form.locator('[name="note"]').fill(pending_note);
  assert.equal(await form.locator('[name="value"]').count(), 0);
  nextPublicationPost = {
    path: '/api/outcome', fields: { operation: 'record_outcome', implementation_id, expected_revision: 0 },
  };
  await form.getByTestId('outcome-save').click();
  const pending = item.locator('[data-testid="outcome-event"][data-revision="1"]');
  await pending.getByText('未取得', { exact: true }).waitFor();
  await pending.getByText(pending_note, { exact: true }).waitFor();
  assert.equal(await pending.getByText('0 件', { exact: true }).count(), 0);
  await checkpoint('observation-recorded');
  const pendingEvidence = await checkpoint('correct-observation');
  await showObservationEvidence(pending, pendingEvidence);

  await pending.getByTestId('outcome-correct').click();
  await form.locator('[name="status"]').selectOption('final');
  await form.locator('[name="value"]').fill('0');
  await form.locator('[name="note"]').fill(measured_note);
  nextPublicationPost = {
    path: '/api/outcome',
    fields: { operation: 'record_outcome', implementation_id, outcome_id: pendingEvidence.outcome_id, expected_revision: 1 },
  };
  await form.getByTestId('outcome-save').click();
  const measured = item.locator(`[data-testid="outcome-event"][data-outcome-id="${pendingEvidence.outcome_id}"][data-revision="2"]`);
  await measured.getByText('確定', { exact: true }).waitFor();
  await measured.getByText('0 件', { exact: true }).waitFor();
  await measured.getByText(measured_note, { exact: true }).waitFor();
  await checkpoint('observation-corrected');
  const measuredEvidence = await checkpoint('check-correction');

  await refreshFromKeyboard(page);
  for (const unimplemented of [saved(page, 'article', 1, session.original), saved(page, 'site', 1)]) {
    await unimplemented.click();
    await page.getByTestId('action-desk').getByText('この版の記録はまだありません。', { exact: true }).waitFor();
    assert.equal(await page.getByTestId('outcome-event').count(), 0);
  }
  await saved(page, 'article', revised.revision, revised.artifact_id).click();
  const otherItem = otherDesk.locator(`[data-testid="action-item"][data-action-id="${other_action_id}"]`);
  await otherItem.getByTestId('action-state').filter({ hasText: /^実施済み$/u }).waitFor();
  await otherItem.getByText(revised.note, { exact: true }).waitFor();
  await otherItem.getByText('この施策の結果はまだ記録されていません。', { exact: true }).waitFor();
  assert.equal(await page.getByTestId('outcome-event').count(), 0);

  await selected.click();
  await item.getByText(social.note, { exact: true }).waitFor();
  await pending.getByText('未取得', { exact: true }).waitFor();
  await measured.getByText('0 件', { exact: true }).waitFor();
  await showObservationEvidence(pending, pendingEvidence);
  await showObservationEvidence(measured, measuredEvidence);
  assert.equal(await page.getByTestId('outcome-event').count(), 2);
  await showEvidence(page, session.old_source, session.old_note);
  assert.equal(await page.locator('#comparison').getByTestId('evidence').count(), 1);
  const mentioned = page.getByTestId('mentioned-article');
  assert.equal(await mentioned.getAttribute('data-artifact-id'), session.original);
  assert.equal(await mentioned.getAttribute('data-revision'), '1');
  await widthFits(page);
  await checkpoint('outcomes-recorded');
}

async function reviseReport(page, session) {
  const original = saved(page, 'report', 1, session.original);
  await original.click();
  await checkFields(page, report);
  await checkReport(page, 4);
  await refreshFromKeyboard(page);
  await showEvidence(page, session.old_source);
  await page.getByTestId('apply-latest').click();
  await checkReport(page, 5);
  await showEvidence(page, session.new_source);
  const body = '訂正後の受付は5件。前期より少なく、原因は未確定。';
  await fill(page, { body });
  const revised = saved(page, 'report', 2, session.original);
  await save(page, revised);
  await original.click();
  await checkFields(page, report);
  await checkReport(page, 4);
  await showEvidence(page, session.old_source);
  await revised.click();
  await checkFields(page, { ...report, body });
  await checkReport(page, 5);
  await showEvidence(page, session.new_source);
}

try {
  const initial = await checkpoint('open');
  const isAcquisition = initial.purpose === 'acquisition';
  assert.ok(isAcquisition || initial.purpose === 'client_operations');
  const kind = isAcquisition ? 'article' : 'report';
  const first = await open(1440, initial, true);
  await fill(first, isAcquisition ? article : report);
  assert.equal(new URL(first.url()).hash, '');
  assert.equal(await first.title(), (isAcquisition ? '自社集客' : '顧客運用') + ' | Strait');
  assert.equal(await first.getByTestId('saved-draft').count(), 0);
  if (!isAcquisition) await checkReport(first, 4);
  await first.getByTestId('save-draft').click();
  const retry = first.getByRole('button', { name: '同じ内容で再試行' });
  await retry.waitFor();
  assert.equal(lostResponses, 1);
  assert.equal(writes.length, 1);
  await checkpoint('response-lost');
  await checkpoint('retry');
  await retry.click();
  await saved(first, kind, 1).waitFor();
  await first.locator('#editor:focus').waitFor();
  assert.equal(await first.getByTestId('saved-draft').count(), 1);
  assert.equal(writes.length, 2);
  assert.deepEqual(writes[0], writes[1]);
  await widthFits(first);
  await first.context().close();
  await checkpoint('saved');

  const session = await checkpoint('open');
  assert.equal(session.purpose, initial.purpose);
  const later = await open(375, session, false);
  await verifyTabOrder(later);
  if (isAcquisition) await reviseArticle(later, session);
  else await reviseReport(later, session);
  await widthFits(later);
  await checkpoint('revised');
  if (isAcquisition) await recordSocialPublication(later, session);
  await checkpoint('revoked');
  if (isAcquisition) await saved(later, 'article', 2, session.original).click();
  await fill(later, { body: '許諾撤回後の編集を保存しようとする。' });
  await later.getByTestId('save-draft').click();
  await later.getByRole('heading', { name: 'この仕事を開けません' }).waitFor();
  for (const id of ['saved-draft', 'evidence', 'comparison-table', 'mentioned-article', 'action-desk', 'outcome-event']) {
    assert.equal(await later.getByTestId(id).count(), 0);
  }
  assert.equal(await later.locator('#body').count(), 0);
  await later.waitForFunction(() => document.title === '仕事を開く | Strait');
  await widthFits(later);
  assert.deepEqual(unexpectedRequests, []);
  assert.deepEqual(errors, []);
  assert.equal(writes.length, isAcquisition ? 6 : 4);
  assert.deepEqual(publicationWrites, isAcquisition ? ['record_action', 'record_action', 'record_outcome', 'record_outcome'] : []);
} finally {
  await browser.close();
  process.stdin.destroy();
}

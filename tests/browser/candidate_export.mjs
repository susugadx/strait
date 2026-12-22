// 一時キーは標準入力から受け取り、CSV の実ファイルをストリームで読む。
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

function workRead(request) {
  return request.method() === 'POST' && new URL(request.url()).pathname === '/api/work'
    && request.postDataJSON().operation === 'read_work';
}

async function readDuringSave(page, scope, status = 'ok') {
  const [response] = await Promise.all([
    page.waitForResponse(response => workRead(response.request())),
    page.getByTestId('candidate-download').click(),
  ]);
  assert.deepEqual(response.request().postDataJSON(), { operation: 'read_work', scope });
  const body = await response.json();
  assert.equal(body.status, status);
  if (status === 'ok') assert.deepEqual(body.result.scope, scope);
  else assert.equal(body.code, 'denied');
}

async function checkPreview(page, expected) {
  const preview = page.getByTestId('candidate-preview');
  const recipients = page.getByTestId('candidate-recipient');
  const range = page.getByTestId('candidate-range');
  const selected = await range.inputValue();
  const shown = await range.locator('option').evaluateAll(items => items.map(item => item.value).filter(Boolean));
  assert.deepEqual(await recipients.evaluateAll(items => items.map(item => item.dataset.candidateId)),
    selected ? [selected] : shown);
  for (const label of await recipients.allTextContents()) assert.match(label, /確認日 .+出典 .+第\d+版/u);
  if (!await preview.isVisible()) await page.getByTestId('candidate-details').click();
  await preview.waitFor();
  assert.equal(await preview.textContent(), expected, 'プレビューの列、値または改行が一致しません');
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    'CSV プレビューが 375 px の画面幅からはみ出しました');
}

async function saveFile(page, scope, expected) {
  await checkPreview(page, expected);
  const [file] = await Promise.all([
    page.waitForEvent('download'),
    readDuringSave(page, scope),
  ]);
  assert.equal(file.suggestedFilename(), 'strait-candidates.csv');
  const chunks = [];
  for await (const chunk of await file.createReadStream()) chunks.push(chunk);
  assert.ok(Buffer.concat(chunks).equals(Buffer.from(expected, 'utf8')),
    'ファイルの UTF-8 バイト列がプレビューおよび実 HTTP の候補と一致しません');
}

async function openExport(page, ids) {
  assert.deepEqual(await page.getByTestId('candidate-option').evaluateAll(nodes =>
    nodes.map(node => node.dataset.candidateId)), ids);
  const range = page.getByTestId('candidate-range');
  if (!await range.isVisible()) await page.getByTestId('candidate-export').click();
  assert.equal(await range.inputValue(), '');
  assert.equal(await page.getByTestId('candidate-preview').isVisible(), false);
  const choices = await range.locator('option').evaluateAll(options =>
    options.filter(option => option.value).map(option => [option.value, option.label]));
  assert.deepEqual(choices.map(([id]) => id), ids);
  return choices;
}

// 実 HTTP の結果を加工せず、保存中のブラウザーへ返す直前で待たせる。
async function changeDuringRead(page, scope, change) {
  await page.evaluate(() => {
    const original = Response.prototype.json;
    Response.prototype.json = async function () {
      const body = await original.call(this);
      if (new URL(this.url).pathname === '/api/work') {
        Response.prototype.json = original;
        await new Promise(resolve => { window.releaseCandidateRead = resolve; });
      }
      return body;
    };
  });
  await readDuringSave(page, scope);
  await page.waitForFunction(() => typeof window.releaseCandidateRead === 'function');
  await change();
  await page.evaluate(async () => {
    window.releaseCandidateRead();
    delete window.releaseCandidateRead;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
}

const browser = await chromium.launch({
  executablePath: process.env.STRAIT_CHROMIUM, args: ['--no-proxy-server', '--disable-background-networking'],
});
try {
  const initial = await checkpoint('open');
  const context = await browser.newContext({
    viewport: { width: 375, height: 812 }, acceptDownloads: true, serviceWorkers: 'block',
  });
  const unexpectedRequests = [];
  await context.route('**/*', route => {
    const request = route.request();
    const { origin, pathname } = new URL(request.url());
    if (origin === initial.origin) {
      if (request.method() === 'GET' || workRead(request)) return route.continue();
      if (request.method() === 'POST' && (pathname === '/api/context'
        || (pathname === '/api/contact' && request.postDataJSON().operation === 'list_contacts'))) {
        return route.continue();
      }
    }
    unexpectedRequests.push(request.resourceType());
    return route.abort();
  });

  const page = await context.newPage();
  page.setDefaultTimeout(7500);
  const errors = [];
  let downloads = 0;
  page.on('pageerror', error => errors.push(error.name));
  page.on('download', () => { downloads += 1; });
  try {
    await page.goto(initial.origin + '/#token=' + initial.token);
  } catch {
    throw new Error('試験用ページに接続できません');
  }
  await page.getByTestId('candidate-export').waitFor();
  assert.equal(new URL(page.url()).hash, '');
  assert.equal(await page.getByTestId('candidate-preview').isVisible(), false);

  const savedButton = page.getByTestId('saved-draft');
  const proposal = page.locator('#proposal');
  const outreach = page.locator('#outreach');
  await savedButton.click();
  assert.equal(await proposal.inputValue(), initial.saved.draft.proposal);
  assert.equal(await outreach.inputValue(), initial.saved.draft.outreach);
  await page.locator('.contact-events').getByText(initial.note, { exact: true }).waitFor();
  assert.ok(!initial.all.includes(initial.note) && !initial.first.includes(initial.note));
  await proposal.fill('保存していない架空の提案');
  await openExport(page, initial.ids);
  await saveFile(page, initial.scope, initial.all);
  const range = page.getByTestId('candidate-range');
  await range.selectOption(initial.ids[0]);
  await saveFile(page, initial.scope, initial.first);
  assert.equal(await proposal.inputValue(), '保存していない架空の提案');
  assert.equal(downloads, 2);
  await checkpoint('initial-checked');

  const corrected = await checkpoint('corrected');
  assert.ok([corrected.all, ...corrected.csv].every(csv => !csv.includes(initial.note)));
  await readDuringSave(page, initial.scope);
  await page.getByTestId('candidate-stopped').waitFor();
  assert.equal(downloads, 2, '訂正前のプレビューを保存しました');

  // 以前の下書きからは当時の宛先と出典を開ける。CSV の候補は現在の比較一覧で決める。
  await savedButton.click();
  await page.getByTestId('archived-candidate').waitFor();
  const original = initial.saved.cited_sources[0].source;
  const evidence = page.locator('#editor').getByTestId('evidence');
  assert.equal(await evidence.getAttribute('data-source-id'), original.source_id);
  assert.equal(await evidence.getAttribute('data-revision'), String(original.revision));

  const region = page.getByLabel('地域', { exact: true });
  await region.fill(corrected.region);
  await openExport(page, [corrected.ids[1]]);
  await saveFile(page, initial.scope, corrected.csv[1]);

  await region.fill('');
  const choices = await openExport(page, corrected.ids);
  for (const [id, label] of choices) assert.ok(label.includes(id.slice(-8)), '同名の候補を選び分けられません');
  await checkPreview(page, corrected.all);
  // 地域を変えるとパネルが作り直される。全社を対象にした確認が後で終わっても保存しない。
  await changeDuringRead(page, initial.scope, async () => {
    await region.fill(corrected.region);
    await range.waitFor({ state: 'hidden' });
  });
  assert.equal(downloads, 3, '地域を変更した後に全社を保存しました');
  await openExport(page, [corrected.ids[1]]);
  await checkPreview(page, corrected.csv[1]);
  await region.fill('');
  await openExport(page, corrected.ids);
  await checkPreview(page, corrected.all);

  await changeDuringRead(page, initial.scope, () => page.getByTestId('candidate-export').click());
  assert.equal(await range.isVisible(), false);
  assert.equal(downloads, 3, 'パネルを閉じた後に保存しました');
  await openExport(page, corrected.ids);
  await range.selectOption(corrected.ids[0]);
  await checkPreview(page, corrected.csv[0]);
  await changeDuringRead(page, initial.scope, () => range.selectOption(corrected.ids[1]));
  assert.equal(await range.inputValue(), corrected.ids[1]);
  await checkPreview(page, corrected.csv[1]);
  assert.equal(downloads, 3, '確認中に選択を変えた候補を保存しました');
  await saveFile(page, initial.scope, corrected.csv[1]);

  await checkpoint('ready-to-revoke');
  await checkpoint('revoked');
  await readDuringSave(page, initial.scope, 'error');
  await page.getByRole('heading', { name: 'この仕事を開けません' }).waitFor();
  for (const id of ['candidate-export', 'candidate-range', 'candidate-preview', 'candidate-download', 'saved-draft']) {
    assert.equal(await page.getByTestId(id).count(), 0);
  }
  await context.close();
  assert.equal(downloads, 4, '訂正、選択変更または撤回後に余分なファイルが保存されました');
  assert.deepEqual(unexpectedRequests, [], '許可したローカル読取以外のブラウザー要求がありました');
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
  process.stdin.destroy();
}

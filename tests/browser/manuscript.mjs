// 一時キーは標準入力から受け取り、保存した Markdown はストリームで読む。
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

function saved(page, { artifact_id, revision }) {
  return page.locator(`[data-testid="saved-draft"][data-artifact-id="${artifact_id}"][data-revision="${revision}"]`);
}

function workRead(request) {
  return request.method() === 'POST' && new URL(request.url()).pathname === '/api/work'
    && request.postDataJSON().operation === 'read_work';
}

function assertMarkdown(text, selected, initial) {
  const { draft, artifact_id, cited_sources } = selected;
  assert.ok(text.includes('社内用'), 'Markdown に社内用の表示がありません');
  for (const value of [artifact_id, draft.metric, draft.headline, draft.article?.artifact_id]) {
    if (value) assert.ok(text.includes(value), 'Markdown に選択版の必要な項目がありません');
  }
  // この本文には両形式のフェンスと、見出し、HTML、画像記法、空行が含まれる。
  const blocks = text.matchAll(/^(`{3,}|~{3,})[ \t]*(?:[a-zA-Z]+)?[ \t]*\n([\s\S]*?)\n\1[ \t]*$/gm);
  assert.ok([...blocks].some(([, fence, contents]) => contents.includes(draft.body)
    && !contents.split('\n').some(line => line.trimStart().startsWith(fence))),
  '保存した本文が途中で終了しないコードフェンスに収まりません');
  let after = -1;
  for (const { source, acquired_at, period } of cited_sources) {
    const reference = ['出典ID: ' + source.source_id, '版: ' + source.revision, '取得日時: ' + acquired_at];
    const position = text.indexOf(reference.join('\n'), after + 1);
    assert.ok(position > after, '保存時の引用と順序が一致しません');
    after = position;
    if (period) {
      for (const value of [period.start_at, period.end_at, period.time_zone]) {
        assert.ok(text.includes(value), '引用の期間または時差がありません');
      }
    }
  }
  for (const version of Object.values(initial.versions)) {
    const hidden = [version.draft.theme, version.draft.rationale, version.draft.demand_hypothesis,
      ...version.cited_content, ...version.cited_sources.flatMap(source => [source.locator, source.usage_terms])];
    if (version !== selected) hidden.push(version.draft.body, version.draft.headline);
    for (const value of hidden) {
      if (value) assert.ok(!text.includes(value), '原稿出力に内部資料または選択外の原稿が混ざりました');
    }
  }
  for (const value of [initial.unsaved, initial.objective, initial.token]) {
    assert.ok(!text.includes(value), '未保存入力、仕事の目的または一時キーが原稿出力に混ざりました');
  }
}

async function readWithClick(page, initial, button, status = 'ok') {
  const [response] = await Promise.all([
    page.waitForResponse(response => workRead(response.request())),
    button.click(),
  ]);
  assert.deepEqual(response.request().postDataJSON(), { operation: 'read_work', scope: initial.scope });
  const body = await response.json();
  assert.equal(body.status, status);
  if (status === 'error') assert.equal(body.code, 'denied');
  else assert.deepEqual(body.result.scope, initial.scope);
}

async function openPreview(page, selected, initial) {
  const panel = page.getByTestId('manuscript-content');
  const { kind, body } = selected.draft;
  await readWithClick(page, initial, page.getByTestId('manuscript-preview'));
  await panel.waitFor();
  const text = await panel.evaluate(element =>
    element instanceof HTMLTextAreaElement ? element.value : element.textContent);
  assert.equal(await panel.locator('a, img, strong[data-fixture]').count(), 0);
  if (kind === 'social') assert.ok(text === body, 'SNS のプレビューが保存本文と一致しません');
  else assertMarkdown(text, selected, initial);
  assert.equal(await page.getByTestId('manuscript-save').count(), kind === 'social' ? 0 : 1);
  assert.equal(await page.getByTestId('manuscript-copy').count(), kind === 'site' ? 0 : 1);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    '原稿プレビューが 375 px の画面幅からはみ出しました');
  return text;
}

async function checkDownload(page, initial, kind, text) {
  const [file] = await Promise.all([
    page.waitForEvent('download'),
    readWithClick(page, initial, page.getByTestId('manuscript-save')),
  ]);
  assert.equal(file.suggestedFilename(), 'strait-' + kind + '.md');
  const bytes = [];
  for await (const chunk of await file.createReadStream()) bytes.push(chunk);
  assert.ok(Buffer.concat(bytes).equals(Buffer.from(text, 'utf8')), 'Markdown ファイルとプレビューが一致しません');
}

async function selectVersion(page, version) {
  const button = saved(page, version);
  await button.click();
  assert.equal(await button.getAttribute('aria-pressed'), 'true');
  assert.equal(await page.getByTestId('manuscript-content').count(), 0, '以前のプレビューが残っています');
}

// HTTP は実応答を使い、ブラウザー内で JSON を呼び出し元へ返す瞬間だけを遅らせる。
async function switchDuringRead(page, initial, action, next) {
  await page.evaluate(() => {
    const original = Response.prototype.json;
    Response.prototype.json = async function () {
      const body = await original.call(this);
      if (new URL(this.url).pathname === '/api/work') {
        Response.prototype.json = original;
        await new Promise(resolve => { window.releaseManuscriptRead = resolve; });
      }
      return body;
    };
  });
  await readWithClick(page, initial, page.getByTestId('manuscript-' + action));
  await page.waitForFunction(() => typeof window.releaseManuscriptRead === 'function');
  if (action === 'copy') {
    assert.equal(await page.evaluate(() => window.manuscriptClipboardWrites.length), 2);
    assert.equal(await page.getByLabel('コピーする本文', { exact: true }).count(), 0);
  }
  await selectVersion(page, next);
  await page.evaluate(async () => {
    window.releaseManuscriptRead();
    delete window.releaseManuscriptRead;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
  assert.equal(await page.getByTestId('manuscript-content').count(), 0, '切替前の応答が表示されました');
}

const browser = await chromium.launch({
  executablePath: process.env.STRAIT_CHROMIUM, args: ['--disable-background-networking'],
});
try {
  const initial = await checkpoint('open');
  const { original, revised, site, social } = initial.versions;
  const context = await browser.newContext({
    viewport: { width: 375, height: 812 }, acceptDownloads: true, serviceWorkers: 'block',
  });
  // OS のクリップボードは開かず、書き込み窓口だけを置換する。
  await context.addInitScript(() => {
    const writes = [];
    window.manuscriptClipboardWrites = writes;
    window.copyGestures = [];
    let clicking = false;
    document.addEventListener('click', () => { clicking = true; }, true);
    document.addEventListener('click', () => { clicking = false; });
    Object.defineProperty(navigator, 'clipboard', {
      value: {
        async write([item]) {
          window.copyGestures.push(clicking);
          if (window.refuseCopy) throw new DOMException('試験用の拒否', 'NotAllowedError');
          const blob = await item.getType('text/plain');
          writes.push(await blob.text());
        },
        async writeText(text) {
          writes.push(text);
        },
      },
    });
  });
  const unexpectedRequests = [];
  const errors = [];
  let downloads = 0;
  async function openWork() {
    const tab = await context.newPage();
    tab.setDefaultTimeout(7500);
    tab.on('download', () => { downloads += 1; });
    tab.on('pageerror', error => errors.push(error.name));
    try {
      await tab.goto(initial.origin + '/#token=' + initial.token);
    } catch {
      throw new Error('試験用ページに接続できません');
    }
    await saved(tab, original).waitFor();
    assert.equal(new URL(tab.url()).hash, '');
    return tab;
  }
  await context.route('**/*', route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === initial.origin && (request.method() === 'GET' || workRead(request)
      || (request.method() === 'POST' && url.pathname === '/api/context'))) return route.continue();
    unexpectedRequests.push(request.method());
    return route.abort();
  });
  const page = await openWork();
  assert.equal(await page.getByTestId('saved-draft').count(), 4);
  await page.getByTestId('new-draft').click();
  assert.equal(await page.getByTestId('manuscript-preview').count(), 0);

  await selectVersion(page, original);
  await checkDownload(page, initial, 'article', await openPreview(page, original, initial));
  const copy = page.getByTestId('manuscript-copy');
  await readWithClick(page, initial, copy);
  await page.waitForFunction(() => window.manuscriptClipboardWrites.length === 1);

  await selectVersion(page, revised);
  await page.locator('#body').fill(initial.unsaved);
  await checkDownload(page, initial, 'article', await openPreview(page, revised, initial));
  assert.ok(await page.locator('#body').inputValue() === initial.unsaved, '出力で編集中の原稿が失われました');
  await page.evaluate(() => { window.refuseCopy = true; });
  await readWithClick(page, initial, copy);
  const manual = page.getByLabel('コピーする本文', { exact: true });
  assert.equal(await manual.textContent(), revised.draft.body);
  const selectAll = page.getByRole('button', { name: '本文を全選択' });
  await selectAll.press('Enter');
  assert.ok(await manual.evaluate((element, expected) => {
    const selection = window.getSelection();
    return document.activeElement === element && selection?.rangeCount === 1
      && selection.getRangeAt(0).toString() === expected;
  }, revised.draft.body), '手動選択した範囲の改行または本文が保存版と一致しません');
  assert.equal(await page.evaluate(() => window.manuscriptClipboardWrites.length), 1);
  await page.evaluate(() => { window.refuseCopy = false; });
  await switchDuringRead(page, initial, 'save', site);
  assert.equal(await manual.count(), 0);

  await checkDownload(page, initial, 'site', await openPreview(page, site, initial));
  await selectVersion(page, social);
  await openPreview(page, social, initial);
  await page.evaluate(() => {
    window.originalWrite = navigator.clipboard.write;
    navigator.clipboard.write = undefined;
  });
  await readWithClick(page, initial, copy);
  await page.waitForFunction(() => window.manuscriptClipboardWrites.length === 2);
  await page.evaluate(() => { navigator.clipboard.write = window.originalWrite; });
  await switchDuringRead(page, initial, 'copy', original);
  await openPreview(page, original, initial);

  assert.deepEqual(await page.evaluate(() => window.copyGestures), [true, true, true]);
  assert.equal(await manual.count(), 0);
  // 許可の撤回で画面が閉じるため、保存とコピーを別のタブで確かめる。
  const copyPage = await openWork();
  await selectVersion(copyPage, original);
  await openPreview(copyPage, original, initial);
  await checkpoint('ready-to-revoke');
  await checkpoint('revoked');
  await readWithClick(copyPage, initial, copyPage.getByTestId('manuscript-copy'), 'error');
  await readWithClick(page, initial, page.getByTestId('manuscript-save'), 'error');
  for (const tab of [copyPage, page]) {
    await tab.getByRole('heading', { name: 'この仕事を開けません' }).waitFor();
    for (const id of ['manuscript-preview', 'manuscript-content', 'manuscript-save', 'manuscript-copy', 'saved-draft']) {
      assert.equal(await tab.getByTestId(id).count(), 0);
    }
    assert.equal(await tab.getByLabel('コピーする本文', { exact: true }).count(), 0);
  }
  assert.deepEqual(await copyPage.evaluate(() => window.copyGestures), [true]);
  assert.equal(await copyPage.evaluate(() => window.manuscriptClipboardWrites.length), 0);

  const writes = await page.evaluate(() => window.manuscriptClipboardWrites);
  assert.ok(writes.length === 2 && writes[0] === original.draft.body && writes[1] === social.draft.body,
    'コピー対象の本文または許可された書込件数が一致しません');
  await context.close();
  assert.equal(downloads, 3, '版切替または撤回後に余分なファイルが保存されました');
  assert.deepEqual(unexpectedRequests, [], '許可したローカル読取以外のブラウザー要求がありました');
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
  process.stdin.destroy();
}

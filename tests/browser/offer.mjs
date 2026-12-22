// 一時キーは標準入力から受け取り、Markdown ファイルはストリームで照合する。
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

function candidate(page, { candidate_id }) {
  return page.getByTestId('candidate-option').and(page.locator('[data-candidate-id="' + candidate_id + '"]'));
}

function saved(page, { artifact_id, revision }) {
  return page.getByTestId('saved-draft').and(page.locator(
    '[data-artifact-id="' + artifact_id + '"][data-revision="' + revision + '"]',
  ));
}

const outputIds = ['offer-content', 'offer-outreach', 'offer-save', 'offer-copy'];

async function noPreview(page) {
  assert.equal(await page.getByLabel('コピーする本文', { exact: true }).count(), 0);
  for (const id of outputIds) assert.equal(await page.getByTestId(id).count(), 0, id);
}

async function widthFits(page) {
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    '提案の画面が 375 px の幅を超えました');
}

function workRead(request) {
  return request.method() === 'POST' && new URL(request.url()).pathname === '/api/work'
    && request.postDataJSON()?.operation === 'read_work';
}

async function readWithClick(page, scope, button, permitted = true) {
  const [response] = await Promise.all([
    page.waitForResponse(res => workRead(res.request())),
    button.click(),
  ]);
  assert.deepEqual(response.request().postDataJSON(), { operation: 'read_work', scope });
  const body = await response.json();
  if (permitted) {
    assert.equal(body.status, 'ok', '出力前の再読取が失敗しました');
    assert.deepEqual(body.result.scope, scope);
  } else {
    assert.equal(body.status === 'error' && body.code === 'denied', true, '撤回後の再読取が拒否されません');
  }
}

function checkMarkdown(text, offer, excluded) {
  assert.ok(text.startsWith('# 社内用の営業提案\n'), 'Markdown の先頭に社内用の表示がありません');
  const blocks = [...text.matchAll(/^(`{3,}|~{3,})[ \t]*\n([\s\S]*?)\n\1[ \t]*$/gm)];
  assert.ok(blocks.some(([, , content]) => {
    const lines = content.split('\n');
    return lines.includes('原稿ID: ' + offer.artifact_id) && lines.includes('版: ' + offer.revision);
  }), '選択した原稿 ID と版が一致しません');
  const lines = text.split('\n');
  assert.ok(lines.includes('宛先名: ' + offer.name) && lines.includes('候補ID: ' + offer.candidate_id),
    '選択した保存版の宛先名と候補 ID がありません');
  assert.ok(blocks.some(([, fence, content]) => content === offer.proposal
    && !content.split('\n').some(line => line.trimStart().startsWith(fence))),
  '保存した提案本文が安全なコードブロックに原文のまま収まりません');
  const sources = [...text.matchAll(/^出典ID: (.+)\n版: (\d+)\n取得日時: (.+)$/gm)]
    .map(([, sourceId, revision, acquiredAt]) => [sourceId, Number(revision), acquiredAt]);
  assert.deepEqual(sources, offer.evidence.map(({ source, acquired_at }) =>
    [source.source_id, source.revision, acquired_at]), '保存時の出典 ID・版・取得日時が一致しません');
  for (const value of [offer.outreach, ...excluded]) {
    assert.ok(!text.includes(value), 'Markdown に本文以外の連絡文、未保存入力、選択外の内容が混ざりました');
  }
}

async function openPreview(page, scope, offer, excluded) {
  await page.getByRole('heading', { name: '提案と初回連絡文', exact: true }).waitFor();
  await readWithClick(page, scope, page.getByTestId('offer-preview'));
  const proposal = page.getByTestId('offer-content');
  const outreach = page.getByTestId('offer-outreach');
  await Promise.all([proposal.waitFor(), outreach.waitFor()]);
  const text = await proposal.textContent();
  checkMarkdown(text, offer, excluded);
  assert.ok(await outreach.textContent() === offer.outreach, '初回連絡文のプレビューが保存本文と一致しません');
  assert.equal(await proposal.locator('a, img, strong[data-fixture]').count(), 0);
  await widthFits(page);
  assert.equal(await page.getByTestId('offer-stopped').count(), 0);
  return text;
}

async function checkDownload(page, scope, text) {
  const [file] = await Promise.all([
    page.waitForEvent('download'),
    readWithClick(page, scope, page.getByTestId('offer-save')),
  ]);
  assert.equal(file.suggestedFilename() === 'strait-proposal.md', true, '提案のファイル名が違います');
  const bytes = [];
  for await (const chunk of await file.createReadStream()) bytes.push(chunk);
  assert.ok(Buffer.concat(bytes).equals(Buffer.from(text, 'utf8')), 'ダウンロードした Markdown はプレビューと異なります');
}

async function chooseVersion(page, offer) {
  const button = saved(page, offer);
  await button.click();
  assert.equal(await button.getAttribute('aria-pressed'), 'true');
  await noPreview(page);
}

async function checkCopy(page, scope, expected) {
  await readWithClick(page, scope, page.getByTestId('offer-copy'));
  await page.waitForFunction(count => window.offerClipboardWrites.length === count, expected.length);
  assert.ok(await page.evaluate(bodies =>
    window.offerClipboardWrites.every((body, index) => body === bodies[index]), expected),
  '書き込まれた本文に欠落・余分な内容・別の版が混ざりました');

  await page.evaluate(() => { window.refuseCopy = true; });
  await readWithClick(page, scope, page.getByTestId('offer-copy'));
  const manual = page.getByLabel('コピーする本文', { exact: true });
  await page.getByRole('button', { name: '本文を全選択' }).press('Enter');
  // DOM の範囲に末尾の改行が含まれても、描画上の選択から消えることがある。
  assert.ok(await manual.evaluate((element, body) => {
    const selected = window.getSelection();
    return document.activeElement === element && selected?.rangeCount === 1
      && selected.getRangeAt(0).toString() === body && selected.toString() === body;
  }, expected.at(-1)), '手動でコピーする本文の選択が保存版と一致しません');
  await widthFits(page);
  await page.evaluate(() => { window.refuseCopy = false; });
}

// 出力前の1回だけ応答を失う。自動での再読込には成功しても出力をやり直さない。
async function interruptCheck(page, scope, action) {
  await page.evaluate(() => {
    const json = Response.prototype.json;
    Response.prototype.json = async function () {
      if (new URL(this.url).pathname === '/api/work') {
        Response.prototype.json = json;
        await json.call(this);
        throw new Error('照合時の応答を取得できません');
      }
      return json.call(this);
    };
  });
  const [context] = await Promise.all([
    page.waitForResponse(response => new URL(response.url()).pathname === '/api/context'),
    readWithClick(page, scope, page.getByTestId('offer-' + action)),
  ]);
  assert.ok(context.ok());
  await page.getByTestId('offer-preview').waitFor();
  const alert = page.getByTestId('offer-stopped');
  await alert.waitFor({ timeout: 5000 });
  assert.match(await alert.innerText(), /中止しました/);
  await noPreview(page);
}

// 実 HTTP の応答を解析した後、画面に結果を渡す直前で止めて操作を重ねる。
async function cancelDuringRead(page, scope, action, cancel) {
  await page.evaluate(() => {
    const json = Response.prototype.json;
    Response.prototype.json = async function () {
      const body = await json.call(this);
      if (new URL(this.url).pathname === '/api/work') {
        Response.prototype.json = json;
        await new Promise(resolve => { window.releaseOfferRead = resolve; });
      }
      return body;
    };
  });
  await readWithClick(page, scope, page.getByTestId('offer-' + action));
  await page.waitForFunction(() => typeof window.releaseOfferRead === 'function');
  await cancel();
  await page.evaluate(async () => {
    window.releaseOfferRead();
    delete window.releaseOfferRead;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
  await noPreview(page);
}

async function exercise(browser, initial) {
  const { origin, scope, token, unsaved } = initial;
  const context = await browser.newContext({
    viewport: { width: 375, height: 812 }, acceptDownloads: true, serviceWorkers: 'block',
  });
  const unexpected = [];
  const errors = [];
  let downloads = 0;
  // OS のクリップボードを使わず、実際に窓口へ渡された本文だけを検査する。
  await context.addInitScript(() => {
    window.offerClipboardWrites = [];
    Object.defineProperty(navigator, 'clipboard', {
      value: {
        async write(items) {
          if (window.refuseCopy) throw new Error('自動コピーを拒否');
          const [item] = items;
          if (items.length !== 1 || item.types.length !== 1 || item.types[0] !== 'text/plain') {
            throw new Error('クリップボード形式が違います');
          }
          const blob = await item.getType('text/plain');
          window.offerClipboardWrites.push(await blob.text());
        },
        async writeText(text) {
          if (window.refuseCopy) throw new Error('自動コピーを拒否');
          window.offerClipboardWrites.push(text);
        },
      },
    });
  });
  await context.route('**/*', route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin === origin) {
      if (req.method() === 'GET' && !url.pathname.startsWith('/api/')) return route.continue();
      if (req.method() === 'POST' && (url.pathname === '/api/context' || workRead(req)
        || (url.pathname === '/api/contact' && req.postDataJSON()?.operation === 'list_contacts'))) {
        return route.continue();
      }
    }
    unexpected.push(req.method());
    return route.abort();
  });

  async function openWork() {
    const page = await context.newPage();
    page.setDefaultTimeout(7500);
    page.on('download', () => { downloads += 1; });
    page.on('pageerror', error => errors.push(error.name));
    try {
      await page.goto(origin + '/#token=' + token);
    } catch {
      throw new Error('試験用ページに接続できません');
    }
    await page.getByRole('heading', { name: '営業先の比較' }).waitFor();
    assert.equal(new URL(page.url()).hash === '', true, '一時キーが表示 URL に残っています');
    return page;
  }

  const page = await openWork();
  assert.equal(await page.getByTestId('saved-draft').count(), 0);
  assert.equal(await page.getByTestId('candidate-option').count(), 2);
  for (const item of initial.candidates) {
    await candidate(page, item).click();
    await page.locator('#proposal').fill(unsaved.proposal);
    await page.locator('#outreach').fill(unsaved.outreach);
    assert.equal(await page.getByTestId('offer-preview').count(), 0);
    await noPreview(page);
  }

  await checkpoint('before-save');
  const original = await checkpoint('saved');
  const excluded = [token, initial.note, ...Object.values(unsaved), ...Object.values(initial.period)];
  function forbiddenFor(offer, candidates, others = []) {
    return [
      ...excluded,
      ...candidates.flatMap(item => [
        ...(item.candidate_id === offer.candidate_id ? [] : [item.candidate_id]),
        ...(item.name === offer.name ? [] : [item.name]),
        item.proposal_basis,
        ...item.evidence.flatMap(evidence => [evidence.locator, evidence.usage_terms]),
      ]),
      ...others.flatMap(item => [item.proposal, item.outreach]),
    ];
  }

  const refresh = page.getByRole('button', { name: '最新を読み込む' });
  await refresh.click();
  await chooseVersion(page, original);
  await page.getByText(initial.note, { exact: true }).waitFor();
  await page.locator('#proposal').fill(unsaved.proposal);
  await page.locator('#outreach').fill(unsaved.outreach);
  await page.locator('[name=contact-note]').fill(unsaved.note);
  const before = await openPreview(page, scope, original, forbiddenFor(original, initial.candidates));
  for (const action of ['save', 'copy']) {
    await interruptCheck(page, scope, action);
    assert.equal(downloads, 0);
    assert.equal(await page.evaluate(() => window.offerClipboardWrites.length), 0);
    const reopened = await openPreview(page, scope, original, forbiddenFor(original, initial.candidates));
    assert.ok(reopened === before, '再読込で提案の版が変わりました');
  }
  await checkDownload(page, scope, before);
  await checkCopy(page, scope, [original.outreach]);
  assert.ok(await page.locator('#proposal').inputValue() === unsaved.proposal
    && await page.locator('#outreach').inputValue() === unsaved.outreach
    && await page.locator('[name=contact-note]').inputValue() === unsaved.note, '出力で編集中の入力が失われました');

  await checkpoint('before-correction');
  const { revised, current, candidates, period } = await checkpoint('corrected');
  excluded.push(...Object.values(period));
  await refresh.click();
  const corrected = [...initial.candidates, ...candidates];
  // 修正後の同名2件をともに選べるが、保存版を選ぶまで出力できない。
  for (const item of candidates) {
    await candidate(page, item).filter({ hasText: item.name }).click();
    assert.equal(await page.getByTestId('offer-preview').count(), 0);
    await noPreview(page);
  }

  const oldExcluded = forbiddenFor(original, corrected, [revised, current]);
  const revisedExcluded = forbiddenFor(revised, corrected, [original, current]);
  await chooseVersion(page, original);
  await page.getByTestId('archived-candidate').waitFor();
  const after = await openPreview(page, scope, original, oldExcluded);
  assert.ok(after === before, '訂正・改訂で旧版の Markdown が変わりました');
  await checkDownload(page, scope, after);
  await cancelDuringRead(page, scope, 'save', () => chooseVersion(page, revised));

  await openPreview(page, scope, revised, revisedExcluded);
  await cancelDuringRead(page, scope, 'copy', () => page.getByTestId('offer-preview').click());
  await openPreview(page, scope, revised, revisedExcluded);
  await checkCopy(page, scope, [original.outreach, revised.outreach]);
  await cancelDuringRead(page, scope, 'copy', () => chooseVersion(page, current));
  await openPreview(page, scope, current, forbiddenFor(current, corrected, [original, revised]));

  // 撤回は画面を閉じるため、保存とコピーを別タブから試す。
  const copyPage = await openWork();
  await chooseVersion(copyPage, original);
  await openPreview(copyPage, scope, original, oldExcluded);
  await checkpoint('ready-to-revoke');
  await checkpoint('revoked');
  await readWithClick(page, scope, page.getByTestId('offer-save'), false);
  await readWithClick(copyPage, scope, copyPage.getByTestId('offer-copy'), false);
  for (const tab of [page, copyPage]) {
    await tab.getByRole('heading', { name: 'この仕事を開けません' }).waitFor();
    assert.equal(await tab.getByTestId('offer-preview').count(), 0);
    assert.equal(await tab.getByTestId('saved-draft').count(), 0);
    assert.equal(await tab.getByLabel('コピーする本文', { exact: true }).count(), 0);
    await noPreview(tab);
  }
  assert.ok(await page.evaluate(expected =>
    window.offerClipboardWrites.length === expected.length
      && window.offerClipboardWrites.every((body, i) => body === expected[i]), [original.outreach, revised.outreach]));
  assert.equal(await copyPage.evaluate(() => window.offerClipboardWrites.length), 0);
  await context.close();
  assert.equal(downloads, 2, '版切替または撤回以降に提案ファイルが保存されました');
  assert.deepEqual(unexpected, [], '許可されたループバックでの読取以外の通信がありました');
  assert.deepEqual(errors, [], 'ブラウザー内で実行エラーが発生しました');
}

const initial = await checkpoint('open');
const browser = await chromium.launch({
  executablePath: process.env.STRAIT_CHROMIUM, args: ['--disable-background-networking'],
});
try {
  await exercise(browser, initial);
} catch (error) {
  // Playwright の診断には操作対象が入ることがある。一時キーを含む文字列は残さない。
  console.error(String(error.stack ?? error).replaceAll(initial.token, '<試験用キー>'));
  process.exitCode = 1;
} finally {
  await browser.close();
  process.stdin.destroy();
}

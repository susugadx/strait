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

const button = (page, name) => page.getByRole('button', { name, exact: true });
const field = (page, name) => page.getByLabel(name, { exact: true });
const rows = page => page.getByRole('listitem');
const basis = target => target.locator('dl[aria-label="候補の根拠"]');
const inspect = (page, index = 0) => button(rows(page).nth(index), '根拠を見る');
const search = page => page.getByRole('searchbox', { name: '会社名・候補 ID・出典 ID で絞り込む', exact: true });
const reviewAll = page => button(page, '絞り込みを解除して全選択を確認');
const oldTime = '2026-12-20T00:00:00Z';
const newTime = '2026-12-22T00:00:00Z';
const widthFits = async page => assert.ok(await page.evaluate(() =>
  document.documentElement.scrollWidth <= window.innerWidth));

async function evidence(page, expected) {
  const actual = await rows(page).evaluateAll(items => items.map(item =>
    [...item.querySelectorAll('dd')].map(entry => entry.textContent)));
  assert.deepEqual(actual, expected.map(([candidate, run, source, revision]) =>
    [candidate, source + ' · 第' + revision + '版', run]));
}

async function checkBasis(page, index, stamp, expected = ['架空候補の比較', '記録なし', stamp, stamp]) {
  const row = rows(page).nth(index);
  await basis(row).waitFor();
  assert.equal(await basis(page).count(), 1);
  assert.deepEqual(await basis(row).locator('dd').allTextContents(), expected);
  assert.equal(await basis(row).locator('a, img').count(), 0);
  await widthFits(page);
}

// 画面の検査に限り、1応答の根拠を差し替える。実際の DB にある値との照合とは分ける。
async function changeDetail(page, change) {
  await page.evaluate(change => {
    const original = window.fetch;
    window.fetch = async (...args) => {
      window.fetch = original;
      const body = await (await original(...args)).json();
      Object.assign(body.result.detail, change);
      return Response.json(body);
    };
  }, change);
}

async function reviewPages(page) {
  const boxes = page.getByRole('checkbox');
  const review = button(page, '選択中のみ');
  const back = button(page, '全件に戻る');
  const forward = button(page, '次のページ');
  for (let i = 0; i < 25; i++) await boxes.nth(i).press('Space');
  await forward.press('Enter');
  await boxes.first().press('Space');
  await review.press('Enter');
  await page.getByText('全101件 · 全ページで選択26件').waitFor();
  await page.getByText('選択中 · 1 / 2 ページ · 1〜25件目（25件）').waitFor();
  await forward.press('Enter');
  await page.getByText('選択中 · 2 / 2 ページ · 26〜26件目（1件）').waitFor();
  await widthFits(page);
  await boxes.first().press('Space');
  await page.getByText('選択中 · 1 / 1 ページ · 1〜25件目（25件）').waitFor();
  await page.getByText('全101件 · 全ページで選択25件').waitFor();
  assert.equal(await rows(page).count(), 25);
  assert.equal(await forward.count(), 0);
  await back.press('Enter');
  await page.getByText('2 / 5 ページ · 26〜50件目（25件）').waitFor();
  assert.ok(!await boxes.first().isChecked());
  await review.press('Enter');
  // 読み直す前に、全件表示とは異なるページと選択がある。
  await page.getByText('選択中 · 1 / 1 ページ · 1〜25件目（25件）').waitFor();
}

// 実際の応答を受け取ってから、入力変更と別の照会を先行させる。
async function holdRead(page, trigger, visible = 0) {
  await page.evaluate(() => {
    const original = window.fetch;
    window.fetch = async (...args) => {
      window.fetch = original;
      const response = await original(...args);
      await response.clone().arrayBuffer();
      await new Promise(resolve => { window.releaseRead = resolve; });
      return response;
    };
  });
  await trigger.click();
  await page.waitForFunction(() => typeof window.releaseRead === 'function');
  assert.equal(await rows(page).count(), visible);
  return () => page.evaluate(async () => {
    window.releaseRead();
    delete window.releaseRead;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
}

async function exercise(browser) {
  const { origin, token, chosen } = await checkpoint('open');
  const context = await browser.newContext({ serviceWorkers: 'block' });
  const interrupted = new Set(['save_selection', 'freeze_selection', 'finish_selection']);
  const writes = [];
  const details = [];
  const reads = [];
  const errors = [];
  await context.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === origin && !url.search) {
      if (request.method() === 'GET') return route.continue();
      if (request.method() === 'POST' && url.pathname === '/api/context') return route.continue();
      if (request.method() === 'POST' && url.pathname === '/api/selection') {
        const body = request.postDataJSON();
        if (['selection_members', 'pending_selection'].includes(body.operation)) {
          reads.push(body);
          return route.continue();
        }
        if (['selection_detail', 'pending_detail'].includes(body.operation)) {
          details.push(body);
          return route.continue();
        }
        writes.push(body);
        if (interrupted.delete(body.operation)) {
          const response = await route.fetch({ maxRedirects: 0 });
          assert.equal((await response.json()).status, 'ok');
          await response.dispose();
          return route.abort();
        }
        return route.continue();
      }
    }
    errors.push('対象外の通信');
    return route.abort();
  });

  async function open(width) {
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    page.on('pageerror', error => errors.push(error.name));
    await page.setViewportSize({ width, height: 812 });
    try {
      await page.goto(origin + '/#token=' + token);
    } catch {
      throw new Error('一時ページに接続できません');
    }
    await page.getByRole('heading', { name: '営業候補の手動確認' }).waitFor();
    assert.equal(new URL(page.url()).hash, '');
    assert.equal(await field(page, '条件 ID').inputValue(), '');
    assert.equal(await field(page, '一括 ID').inputValue(), '');
    return page;
  }

  const first = await open(1280);
  await field(first, '地域').fill('架空市');
  await field(first, '業種').fill('架空業種');
  await field(first, '業種').press('Enter');
  const retry = button(first, '同じ内容で再試行');
  await retry.waitFor();
  assert.ok(!await field(first, '地域').isEditable());
  const view = await field(first, '条件 ID').inputValue();
  await retry.click();
  await first.getByText('全100件 · 全ページで選択0件').waitFor();
  await first.getByText('1 / 4 ページ · 1〜25件目（25件）').waitFor();
  assert.equal(await rows(first).count(), 25);
  assert.ok(await button(first, '前のページ').isDisabled());
  assert.equal(writes[0].view_id, view);
  assert.deepEqual(writes[0], writes[1]);
  assert.equal(await first.getByRole('checkbox', { name: '同名の架空候補' }).count(), 2);
  const boxes = first.getByRole('checkbox');
  await boxes.first().focus();
  for (let i = 0; i < 3; i++) {
    if (i) {
      await first.keyboard.press('Tab');
      assert.ok(await inspect(first, i - 1).evaluate(element => document.activeElement === element));
      await first.keyboard.press('Tab');
    }
    await first.keyboard.press('Space');
  }
  await first.getByText('全100件 · 全ページで選択3件').waitFor();
  assert.equal(details.length, 0);
  await inspect(first).press('Enter');
  await checkBasis(first, 0, oldTime);
  assert.ok(await button(first, '根拠を閉じる').evaluate(element => document.activeElement === element));
  await inspect(first, 1).press('Enter');
  await checkBasis(first, 1, oldTime);
  assert.deepEqual(details, chosen.slice(0, 2).map(([candidate_id]) =>
    ({ operation: 'selection_detail', scope: writes[0].scope, view_id: view, candidate_id })));
  assert.equal(await first.getByRole('checkbox', { checked: true }).count(), 3);
  const beforeFilter = [reads.length, writes.length, details.length];
  const filter = search(first);
  const freeze = button(first, '選んだ候補を固定する');
  await filter.fill(' 同名の架空候補 ');
  await first.getByText('該当2件', { exact: true }).waitFor();
  await evidence(first, chosen.slice(0, 2));
  assert.equal(await basis(first).count(), 0);
  assert.ok(await freeze.isDisabled());
  await filter.fill(chosen[1][0].toUpperCase());
  await evidence(first, [chosen[1]]);
  await filter.fill(chosen[0][2]);
  await evidence(first, [chosen[0]]);
  await boxes.first().press('Space');
  await first.getByText('全100件 · 全ページで選択2件').waitFor();
  await filter.fill('該当しない架空名');
  await first.getByText('該当0件', { exact: true }).waitFor();
  assert.equal(await rows(first).count(), 0);
  assert.ok(await freeze.isDisabled());
  await reviewAll(first).press('Enter');
  await first.getByRole('heading', { name: '選択中の候補' }).waitFor();
  assert.equal(await filter.inputValue(), '');
  await evidence(first, chosen.slice(1));
  assert.ok(await freeze.isEnabled());
  await button(first, '全件に戻る').press('Enter');
  await boxes.first().press('Space');
  await first.getByText('全100件 · 全ページで選択3件').waitFor();
  assert.deepEqual([reads.length, writes.length, details.length], beforeFilter);
  await button(first, '次のページ').press('Enter');
  await first.getByText('2 / 4 ページ · 26〜50件目（25件）').waitFor();
  assert.equal(await basis(first).count(), 0);
  assert.equal(await first.getByRole('checkbox', { checked: true }).count(), 0);
  await boxes.first().press('Space');
  await first.getByText('全100件 · 全ページで選択4件').waitFor();
  await button(first, '前のページ').press('Enter');
  assert.equal(await first.getByRole('checkbox', { checked: true }).count(), 3);
  await button(first, '次のページ').press('Enter');
  assert.ok(await boxes.first().isChecked());
  await boxes.first().press('Space');
  await first.getByText('全100件 · 全ページで選択3件').waitFor();
  await button(first, '選択中のみ').press('Enter');
  await evidence(first, chosen);
  await inspect(first, 2).press('Enter');
  await checkBasis(first, 2, oldTime);
  await button(first, '根拠を閉じる').press('Enter');
  const late = await holdRead(first, inspect(first, 2), 3);
  await button(first, '全件に戻る').press('Enter');
  await first.getByText('2 / 4 ページ · 26〜50件目（25件）').waitFor();
  // 確定する3件はすべて、今は表示されていない1ページ目の候補。
  await button(first, '選んだ候補を固定する').click();
  await retry.waitFor();
  await late();
  assert.equal(await basis(first).count(), 0);
  assert.equal(details.length, 4);
  assert.equal(await rows(first).count(), 0);
  const batch = await field(first, '一括 ID').inputValue();
  await retry.click();
  await first.getByText('現在確認できる対象 3件').waitFor();
  assert.equal(await button(first, '選択中のみ').count(), 0);
  assert.equal(writes[2].batch_id, batch);
  assert.deepEqual(writes[2].candidate_ids, chosen.map(([id]) => id));
  assert.deepEqual(writes[2], writes[3]);
  await evidence(first, chosen);
  const loaded = await holdRead(first, inspect(first, 1), 3);
  assert.ok(await button(first, '確認を完了する').evaluateAll(buttons =>
    buttons.length === 3 && buttons.every(button => button.disabled)));
  await loaded();
  await checkBasis(first, 1, oldTime);
  assert.deepEqual(details.at(-1), { operation: 'pending_detail', scope: writes[0].scope,
    batch_id: batch, candidate_id: chosen[1][0] });
  // 未読の1件目も従来どおり完了できる。
  await button(first, '確認を完了する').first().click();
  await first.getByText('現在確認できる対象 2件').waitFor();
  await first.getByText(/完了操作の結果は不明/).waitFor();
  assert.equal(await retry.count(), 0);
  assert.equal(writes.length, 5);
  await evidence(first, chosen.slice(1));
  await checkpoint('finished');

  const latest = await checkpoint('changed');
  assert.equal(latest[2], chosen[2][2]);
  const revisedBasis = [
    '<img src="/架空資料"> https://selection.example.invalid/',
    '受付時間\n連絡方法',
    '2026-12-22T00:01:00Z',
    newTime,
  ];
  const next = await open(375);
  const refresh = button(next, '最新の候補を開く');
  const resume = button(next, '未完了分を開く');
  await field(next, '条件 ID').fill(view);
  await refresh.click();
  await next.getByText('全101件 · 全ページで選択0件').waitFor();
  assert.equal(await rows(next).count(), 25);
  assert.deepEqual(await rows(next).first().locator('dd').allTextContents(),
    [latest[0], latest[2] + ' · 第2版', latest[1]]);
  await inspect(next).press('Enter');
  await checkBasis(next, 0, newTime, revisedBasis);
  assert.equal(await next.getByRole('checkbox', { checked: true }).count(), 0);
  const choices = next.getByRole('checkbox');
  const forward = button(next, '次のページ');
  const review = button(next, '選択中のみ');
  const back = button(next, '全件に戻る');
  const narrowFilter = search(next);
  const beforePaging = reads.length;
  await narrowFilter.fill('架空候補30');
  await next.getByText('該当100件', { exact: true }).waitFor();
  await next.getByText('1 / 4 ページ · 1〜25件目（25件）').waitFor();
  await forward.press('Enter');
  await next.getByText('2 / 4 ページ · 26〜50件目（25件）').waitFor();
  assert.equal(await narrowFilter.inputValue(), '架空候補30');
  assert.equal(await basis(next).count(), 0);
  assert.equal(reads.length, beforePaging);
  await widthFits(next);
  await refresh.click();
  await next.getByText('1 / 5 ページ · 1〜25件目（25件）').waitFor();
  assert.equal(await narrowFilter.inputValue(), '');
  await reviewPages(next);
  await refresh.click();
  await next.getByText('1 / 5 ページ · 1〜25件目（25件）').waitFor();
  await next.getByText('全101件 · 全ページで選択0件').waitFor();
  assert.ok(!await choices.first().isChecked());
  await choices.first().check();
  await review.press('Enter');
  await choices.first().press('Space');
  await next.getByText(/選択中の候補はありません/).waitFor();
  assert.equal(await next.getByRole('navigation', { name: '候補のページ' }).count(), 0);
  assert.ok(await button(next, '選んだ候補を固定する').isDisabled());
  assert.ok(await back.evaluate(element => document.activeElement === element));
  await next.keyboard.press('Enter');
  await choices.first().check();
  await choices.nth(1).check();
  for (let i = 0; i < 4; i++) await forward.press('Enter');
  await next.getByText('5 / 5 ページ · 101〜101件目（1件）').waitFor();
  assert.ok(await forward.isDisabled());
  assert.equal(await rows(next).count(), 1);
  await widthFits(next);
  const lastEvidence = await rows(next).locator('dd').allTextContents();
  const lastId = lastEvidence[0];
  assert.notEqual(lastId, latest[0]);
  await choices.first().press('Space');
  await review.press('Enter');
  await next.getByText('選択中 · 1 / 1 ページ · 1〜3件目（3件）').waitFor();
  await choices.nth(1).press('Space');
  await next.getByText('全101件 · 全ページで選択2件').waitFor();
  assert.deepEqual(await rows(next).first().locator('dd').allTextContents(),
    [latest[0], latest[2] + ' · 第2版', latest[1]]);
  assert.deepEqual(await rows(next).last().locator('dd').allTextContents(), lastEvidence);
  await widthFits(next);
  await back.press('Enter');
  await next.getByText('5 / 5 ページ · 101〜101件目（1件）').waitFor();
  assert.ok(await choices.first().isChecked());
  await review.press('Enter');
  const delayed = await holdRead(next, inspect(next), 2);
  await narrowFilter.fill(lastId);
  await next.getByText('絞り込みの外に選択中の候補が1件あります。', { exact: true }).waitFor();
  await next.getByText('選択中 · 1 / 1 ページ · 1〜1件目（1件）').waitFor();
  assert.equal(await choices.count(), 1);
  assert.ok(await choices.first().isChecked());
  assert.ok(await button(next, '選んだ候補を固定する').isDisabled());
  await widthFits(next);
  await delayed();
  await next.getByText('根拠を読み込んでいます…').waitFor({ state: 'hidden' });
  assert.equal(await basis(next).count(), 0);
  await reviewAll(next).press('Enter');
  await next.getByText('該当2件', { exact: true }).waitFor();
  await inspect(next, 1).press('Enter');
  await checkBasis(next, 1, newTime);
  assert.equal(details.at(-1).candidate_id, lastId);
  await inspect(next).press('Enter');
  await checkBasis(next, 0, newTime, revisedBasis);
  await button(next, '選んだ候補を固定する').click();
  await next.getByText('現在確認できる対象 2件').waitFor();
  assert.deepEqual(writes[5].candidate_ids, [latest[0], lastId]);
  assert.notEqual(writes[5].batch_id, batch);
  assert.deepEqual(await rows(next).evaluateAll(items => items.map(item => item.querySelector('dd').textContent)),
    [latest[0], lastId]);
  const release = await holdRead(next, refresh);
  await field(next, '一括 ID').fill(batch);
  await resume.click();
  await next.getByText('現在確認できる対象 1件').waitFor();
  await release();
  await evidence(next, [chosen[2]]);
  await narrowFilter.fill('該当しない架空名');
  await next.getByText('該当0件', { exact: true }).waitFor();
  assert.equal(await button(next, '確認を完了する').count(), 0);
  await narrowFilter.fill(chosen[2][2]);
  await evidence(next, [chosen[2]]);
  await inspect(next).press('Enter');
  await checkBasis(next, 0, oldTime);
  assert.deepEqual(details.at(-1), { operation: 'pending_detail', scope: writes[0].scope,
    batch_id: batch, candidate_id: chosen[2][0] });
  await button(next, '根拠を閉じる').press('Enter');
  await changeDetail(next, { source_revision: 2, proposal_basis: '表示してはいけない架空の本文' });
  await inspect(next).press('Enter');
  await next.getByText(/根拠を確認できません/).waitFor();
  assert.equal(await next.getByText('表示してはいけない架空の本文').count(), 0);
  assert.equal(await button(next, '確認を完了する').count(), 0);
  assert.equal(await rows(next).count(), 0);
  await resume.click();
  await next.getByText('現在確認できる対象 1件').waitFor();
  assert.equal(await narrowFilter.inputValue(), '');
  await evidence(next, [chosen[2]]);
  assert.ok(await button(next, '確認を完了する').isEnabled());
  await checkpoint('resumed');
  await checkpoint('reissued');
  await field(next, '一括 ID').fill(view);
  assert.equal(await rows(next).count(), 0);
  await resume.click();
  await next.getByText('現在確認できる対象 0件').waitFor();
  assert.equal(await next.getByRole('navigation', { name: '候補のページ' }).count(), 0);
  await next.getByText(/現在表示できる候補がありません/).waitFor();
  await field(next, '一括 ID').fill(batch);
  await resume.click();
  await next.getByText('現在確認できる対象 1件').waitFor();
  await evidence(next, [chosen[2]]);
  await refresh.click();
  await choices.first().check();
  await review.press('Enter');
  await field(next, '地域').fill('別の架空市');
  assert.equal(await rows(next).count(), 0);
  assert.equal(await back.count(), 0);
  await refresh.click();
  await next.getByText('全101件 · 全ページで選択0件').waitFor();
  await choices.first().check();
  await review.press('Enter');
  const third = await open(375);
  await field(third, '一括 ID').fill(batch);
  await button(third, '未完了分を開く').click();
  await inspect(third).press('Enter');
  await checkBasis(third, 0, oldTime);
  await button(third, '根拠を閉じる').press('Enter');
  await checkpoint('revoke');
  await checkpoint('revoked');

  const deniedDetail = await holdRead(third, inspect(third), 1);
  await search(third).fill('該当しない架空名');
  await third.getByText('該当0件', { exact: true }).waitFor();
  await deniedDetail();
  await third.getByText('この仕事を開けません').waitFor();
  await next.bringToFront();
  const denied = await holdRead(next, resume);
  await field(next, '一括 ID').fill('');
  await denied();
  await next.getByText('この仕事を開けません').waitFor();
  await first.bringToFront();
  await button(first, '確認を完了する').last().click();
  await first.getByText('この仕事を開けません').waitFor();
  for (const page of [first, next, third]) {
    assert.equal(await basis(page).count(), 0);
    assert.equal(await rows(page).count(), 0);
    assert.equal(await page.getByRole('textbox').count(), 0);
    assert.equal(await search(page).count(), 0);
  }
  assert.equal(writes.length, 7);
  assert.equal(details.length, 13);
  assert.deepEqual(errors, []);
}

const browser = await chromium.launch({
  executablePath: process.env.STRAIT_CHROMIUM, args: ['--no-proxy-server', '--disable-background-networking'],
});
try {
  await exercise(browser);
} finally {
  await browser.close();
  process.stdin.destroy();
}

// 権限のある架空の一時リンクを標準入力で受け取る。
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { createInterface } from 'node:readline';

const { chromium } = createRequire(import.meta.url)(process.env.STRAIT_PLAYWRIGHT ?? 'playwright-core');
const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();

async function checkpoint(stage) {
  console.log(stage);
  const { done, value } = await input.next();
  if (done) throw new Error('試験用サーバーが停止しました');
  return JSON.parse(value);
}

async function fill(form, fields, suffix = '') {
  for (const [name, value] of Object.entries(fields)) {
    const field = form.locator('[name="' + name + suffix + '"]');
    if (await field.evaluate(el => el.tagName === 'SELECT')) await field.selectOption(value);
    else await field.fill(value);
  }
}

async function readAgain(page) {
  await Promise.all([
    page.waitForResponse(response => new URL(response.url()).pathname === '/api/work'
      && response.request().postDataJSON()?.operation === 'read_work'),
    page.getByTestId('ideas-refresh').click(),
  ]);
  await page.locator('[data-testid="ideas-refresh"]:enabled').waitFor();
}

async function fits(page) {
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
}

async function selectOption(page, id, revision) {
  await page.locator('[data-testid="ideas-option"][data-option-id="' + id + '"]').click();
  const detail = page.locator('[data-testid="ideas-option-detail"][data-option-id="' + id + '"]');
  await detail.waitFor();
  if (await detail.getAttribute('data-revision') !== String(revision)) {
    await page.getByTestId('ideas-version').selectOption(String(revision));
  }
  await page.locator('[data-testid="ideas-option-detail"][data-revision="' + revision + '"]').waitFor();
  return detail;
}

async function checkDueJudgments(page, judgments) {
  await page.clock.setSystemTime(new Date('2027-03-10T01:00:01Z'));
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  const buttons = judgments.map(judgment =>
    page.locator('[data-testid="ideas-due-review"][data-result-id="' + judgment.result_id + '"]'));
  await buttons[1].waitFor();

  await page.getByTestId('ideas-add-result').click();
  const form = page.getByTestId('ideas-result-form');
  const draft = form.locator('[name="observed"]');
  await draft.fill('別の判断を開く前の未保存入力');
  for (const button of buttons) assert.ok(await button.isDisabled());
  assert.equal(await draft.inputValue(), '別の判断を開く前の未保存入力');
  await form.getByRole('button', { name: 'キャンセル' }).click();

  const detail = page.getByTestId('ideas-option-detail');
  assert.notEqual(await detail.getAttribute('data-option-id'), judgments[0].option.option_id);
  const rows = detail.getByTestId('ideas-result');
  for (const [index, judgment] of judgments.entries()) {
    const { option, period, source_versions } = judgment;
    const button = buttons[index];
    const label = (await button.innerText()).replace(/\s+/g, ' ').trim();
    const start = period.start_at.slice(0, 10).replaceAll('-', '/');
    assert.ok(label.includes(start));
    assert.ok(label.includes(judgment.result_id.slice(-8)));
    const named = page.getByRole('button', { name: label, exact: true });
    assert.equal(await named.count(), 1);
    if (index === 0) await named.press('Enter');
    else await named.click();

    assert.equal(await detail.getAttribute('data-option-id'), option.option_id);
    assert.equal(await detail.getAttribute('data-revision'), String(option.revision));
    assert.equal(await rows.count(), 2);
    const row = rows.nth(index);
    assert.equal(await row.getAttribute('data-result-id'), judgment.result_id);
    assert.ok(await row.evaluate(element => {
      const { top } = element.getBoundingClientRect();
      return document.activeElement === element && top >= 0 && top < window.innerHeight;
    }));
    await row.getByText(judgment.observed, { exact: true }).waitFor();
    await row.getByText(judgment.reason, { exact: true }).waitFor();
    await row.getByText(new RegExp(start + ' 09:00')).waitFor();
    await row.locator('summary').click();
    const source = row.getByTestId('ideas-source');
    await source.waitFor();
    assert.equal(await source.getAttribute('data-source-id'), source_versions[0].source_id);
    assert.equal(await source.getAttribute('data-revision'), String(source_versions[0].revision));
    await fits(page);
  }
  await buttons[0].click();
  assert.ok(await rows.first().evaluate(element => document.activeElement === element));
}

async function revisitRestored(page, restored, saves, receipts) {
  const { access, room, rental, question, history } = restored;
  if (access === 'denied') {
    await page.getByRole('heading', { name: 'この仕事を開けません' }).waitFor();
    assert.equal(await page.getByTestId('ideas-option').count(), 0);
    assert.equal(await page.getByTestId('ideas-result').count(), 0);
    assert.equal(await page.getByTestId('ideas-source').count(), 0);
    const body = await page.locator('body').textContent();
    for (const text of [question, history.previous, history.latest, '返却対応が負担']) assert.ok(!body.includes(text));
    assert.equal(saves.length, 0);
    return;
  }

  const version = page.getByTestId('ideas-revision');
  await version.filter({ hasText: '第 5 版' }).waitFor();
  await page.getByText(question, { exact: true }).waitFor();
  const cards = page.getByTestId('ideas-option');
  assert.equal(await cards.count(), 2);
  assert.equal(await cards.nth(0).locator('strong').innerText(), await cards.nth(1).locator('strong').innerText());
  const judgments = page.getByTestId('ideas-result');
  const detail = await selectOption(page, room, 4);
  assert.ok((await detail.innerText()).includes('架空の予約 2 件を想定'));
  assert.equal(await judgments.count(), 0);
  await selectOption(page, room, 2);
  await page.getByRole('button', { name: /最新版と比べる/ }).click();
  const comparison = page.getByTestId('ideas-changes').locator('[data-change="complaints"]');
  for (const [v, text, revision] of [[2, history.previous, '1'], [4, history.latest, '2']]) {
    const cell = comparison.locator('[data-version="' + v + '"]');
    assert.ok((await cell.innerText()).includes(text));
    await cell.locator('summary').click();
    const source = cell.getByTestId('ideas-source');
    assert.equal(await source.getAttribute('data-source-id'), history.source.source_id);
    assert.equal(await source.getAttribute('data-revision'), revision);
    assert.ok((await source.innerText()).includes(history.region));
  }
  await selectOption(page, rental, 2);
  assert.equal(await judgments.count(), 0);
  await selectOption(page, rental, 1);
  assert.equal(await judgments.count(), 2);
  await judgments.getByText('返却対応が負担で、希望者もいなかった。', { exact: true }).waitFor();
  await judgments.getByText('受け渡しの方法を変えて次回試す。', { exact: true }).waitFor();
  await fits(page);
  assert.equal(saves.length, 0);

  // 復元後の新しい追記。保存拒否の応答は落とさず、許可がある場合だけ応答消失を再現する。
  await page.getByTestId('ideas-add-result').click();
  await fill(page.getByTestId('ideas-result-form'), {
    start: '2027-02-01T09:00', end: '2027-02-02T09:00', zone: '+09:00',
    observed: '再確認で希望者が2名いた。', decision: 'continue',
    reason: '当初の方法でも希望が続いたため。', decided: '2027-02-02T10:00', reevaluate: '2027-03-01T09:00',
  });
  if (access === 'read') {
    await readAgain(page);
    assert.equal(await page.getByTestId('ideas-result-form').locator('[name="observed"]').inputValue(),
      '再確認で希望者が2名いた。');
    assert.equal(saves.length, 0);
  }
  await page.getByTestId('ideas-save-result').click();
  if (access === 'read') {
    await page.getByText('保存の許可を確認できません。', { exact: true }).waitFor();
    await version.filter({ hasText: '第 5 版' }).waitFor();
    const retained = page.getByTestId('ideas-result-form');
    assert.equal(await retained.locator('[name="observed"]').inputValue(), '再確認で希望者が2名いた。');
    assert.equal(await retained.locator('[name="decision"]').inputValue(), 'continue');
    const reason = retained.locator('[name="reason"]');
    assert.equal(await reason.inputValue(), '当初の方法でも希望が続いたため。');
    await reason.fill('再検討中');
    assert.equal(await reason.inputValue(), '再検討中');
    assert.deepEqual(receipts, [{ status: 'error', code: 'denied' }]);
    assert.equal(saves.length, 1);
    assert.equal(await page.getByTestId('ideas-retry').count(), 0);
  } else {
    assert.equal(access, 'write');
    await page.getByTestId('ideas-retry').click();
    await version.filter({ hasText: '第 6 版' }).waitFor();
    assert.equal(saves.length, 2);
    assert.deepEqual(saves[1], saves[0]);
    assert.equal(receipts[0].result.revision, 6);
    assert.deepEqual(receipts[1], receipts[0]);
  }
  assert.deepEqual(saves[0].record.results.at(-1).option, { option_id: rental, revision: 1 });
  await page.reload();
  await selectOption(page, rental, 1);
  assert.equal(await judgments.count(), access === 'write' ? 3 : 2);
  assert.equal(await judgments.getByText('再確認で希望者が2名いた。', { exact: true }).count(), access === 'write' ? 1 : 0);
  await selectOption(page, rental, 2);
  assert.equal(await judgments.count(), 0);
}

async function observeSaves(context, origin, limit, dropFirstResponse) {
  const saves = [];
  const unexpected = [];
  const errors = [];
  const receipts = [];
  await context.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === origin) {
      if (request.method() === 'GET') return route.continue();
      if (request.method() === 'POST' && url.pathname === '/api/context') return route.continue();
      if (request.method() === 'POST' && url.pathname === '/api/work') {
        const body = request.postDataJSON();
        if (body.operation === 'read_work') return route.continue();
        if (body.operation === 'save_draft' && saves.length < limit) {
          const firstAttempt = !saves.some(save => save.request_id === body.request_id);
          saves.push(body);
          const response = await route.fetch({ maxRedirects: 0 });
          try {
            receipts.push(await response.json());
            if (firstAttempt && dropFirstResponse(body)) await route.abort();
            else await route.fulfill({ response });
          } finally {
            await response.dispose();
          }
          return;
        }
      }
    }
    unexpected.push(request.method());
    await route.abort();
  });
  return { saves, unexpected, errors, receipts };
}

async function openWork(context, origin, token, errors) {
  const page = await context.newPage();
  await page.clock.install();
  page.setDefaultTimeout(7500);
  page.on('pageerror', error => errors.push(error.name));
  try {
    await page.goto(origin + '/#token=' + token);
  } catch {
    throw new Error('試験用ページに接続できません');
  }
  return page;
}

async function compareTabs(browser, origin, token, option) {
  const firstInput = {
    start: '2027-02-01T09:00', end: '2027-02-02T09:00', zone: '+09:00',
    observed: '午前の受け渡しを希望した人が3名いた。', decision: 'continue',
    reason: '午前の受付を継続する。', decided: '2027-02-02T10:00', reevaluate: '2027-03-01T09:00',
  };
  const staleInput = {
    start: '2027-02-03T09:00', end: '2027-02-04T09:00', zone: '+09:00',
    observed: '夕方の受け渡しを希望した人が1名いた。', decision: 'change',
    reason: '夕方は窓口を変えて再確認する。', decided: '2027-02-04T10:00', reevaluate: '2027-03-02T09:00',
  };
  const context = await browser.newContext({ viewport: { width: 375, height: 812 }, serviceWorkers: 'block' });
  const { saves, unexpected, errors, receipts } = await observeSaves(context, origin, 4,
    body => body.record.results.at(-1).observed === firstInput.observed);
  const version = (page, revision) => page.getByTestId('ideas-revision').filter({ hasText: '第 ' + revision + ' 版' });
  const first = await openWork(context, origin, token, errors);
  const stale = await openWork(context, origin, token, errors);
  for (const [tab, fields] of [[first, firstInput], [stale, staleInput]]) {
    await version(tab, 5).waitFor();
    await selectOption(tab, option.option_id, option.revision);
    assert.equal(await tab.getByTestId('ideas-result').count(), 2);
    assert.equal(new URL(tab.url()).hash, '');
    await tab.getByTestId('ideas-add-result').click();
    await fill(tab.getByTestId('ideas-result-form'), fields);
  }

  await first.getByTestId('ideas-save-result').click();
  const retry = first.getByTestId('ideas-retry');
  await retry.waitFor();
  assert.equal(saves.length, 1);
  assert.equal(receipts[0].result.revision, 6);
  const firstResult = saves[0].record.results.at(-1);
  assert.deepEqual(firstResult.option, option);
  assert.equal(await version(stale, 5).count(), 1);
  const staleResults = stale.getByTestId('ideas-result');
  assert.equal(await staleResults.getByText(firstInput.observed, { exact: true }).count(), 0);

  await stale.getByTestId('ideas-save-result').click();
  await stale.getByText('仕事が更新されました。読み直した版を確認してから入力してください。', { exact: true }).waitFor();
  await version(stale, 6).waitFor();
  await staleResults.getByText(firstInput.observed, { exact: true }).waitFor();
  assert.equal(await staleResults.count(), 3);
  const retained = stale.getByTestId('ideas-result-form');
  for (const name of ['observed', 'decision', 'reason']) {
    assert.equal(await retained.locator('[name="' + name + '"]').inputValue(), staleInput[name]);
  }
  assert.equal(await stale.getByTestId('ideas-retry').count(), 0);
  assert.equal(saves.length, 2);
  assert.notEqual(saves[1].request_id, saves[0].request_id);
  assert.deepEqual(receipts[1], { status: 'error', code: 'conflict' });
  assert.deepEqual(saves[1].record.results.slice(0, -1), saves[0].record.results.slice(0, -1));
  const rejectedResult = saves[1].record.results.at(-1);
  assert.deepEqual(rejectedResult.option, option);
  await checkpoint('tab-conflict');
  await checkpoint('conflict-checked');

  await stale.getByTestId('ideas-save-result').click();
  await stale.getByText('保存しました · 仕事の第 7 版', { exact: true }).waitFor();
  await version(stale, 7).waitFor();
  assert.equal(saves.length, 3);
  assert.notEqual(saves[2].request_id, saves[1].request_id);
  assert.equal(receipts[2].result.revision, 7);
  const secondResult = saves[2].record.results.at(-1);
  assert.deepEqual({ ...secondResult, result_id: rejectedResult.result_id }, rejectedResult);
  assert.deepEqual(saves[2].record.results, [...saves[0].record.results, secondResult]);

  await retry.click();
  await first.getByText('保存しました · 仕事の第 6 版', { exact: true }).waitFor();
  await stale.reload();
  for (const tab of [first, stale]) {
    await version(tab, 7).waitFor();
    await selectOption(tab, option.option_id, option.revision);
    const results = tab.getByTestId('ideas-result');
    assert.equal(await results.count(), 4);
    for (const fields of [firstInput, staleInput]) {
      assert.equal(await results.getByText(fields.observed, { exact: true }).count(), 1);
    }
  }
  assert.equal(await retry.count(), 0);
  assert.equal(saves.length, 4);
  assert.deepEqual(saves[3], saves[0]);
  assert.deepEqual(receipts[3], receipts[0]);
  assert.deepEqual(unexpected, []);
  assert.deepEqual(errors, []);
  await context.close();
}

async function exercise(browser) {
  const { origin, token, scope, question, options, restored } = await checkpoint('open');
  const context = await browser.newContext({ viewport: { width: 375, height: 812 }, serviceWorkers: 'block' });
  // 2案の作成、結果の追記、試算の保存、再評価で、それぞれ最初の保存応答だけを届けない。
  const { saves, unexpected, errors, receipts } = await observeSaves(context, origin, 9,
    () => !restored || restored.access === 'write');
  const page = await openWork(context, origin, token, errors);
  if (restored) {
    await revisitRestored(page, restored, saves, receipts);
    assert.equal(new URL(page.url()).hash, '');
    assert.deepEqual(unexpected, []);
    assert.deepEqual(errors, []);
    await context.close();
    return;
  }
  const create = page.getByTestId('ideas-create');
  await create.waitFor();
  assert.equal(new URL(page.url()).hash, '');
  await fill(create, { question });
  for (const [i, option] of options.entries()) {
    const form = create.getByTestId('ideas-option-input').nth(i);
    await fill(form, {
      name: option.name, proposal: option.proposal, hypothesis: option.demand_hypothesis,
      method: option.test_plan.method, criteria: option.test_plan.criteria,
    }, String(i + 1));
  }
  const observer = await openWork(context, origin, token, errors);
  const observerCreate = observer.getByTestId('ideas-create');
  await fill(observerCreate, { question: '保存しない別タブの問い' });
  await readAgain(page);
  assert.equal(await create.locator('[name="question"]').inputValue(), question);
  for (const [i, option] of options.entries()) {
    assert.equal(await create.locator('[name="proposal' + (i + 1) + '"]').inputValue(), option.proposal);
  }
  assert.equal(saves.length, 0);
  await fits(page);
  await page.getByTestId('ideas-save-initial').click();
  await page.getByTestId('ideas-retry').waitFor();
  assert.equal(receipts.length, 1);
  assert.equal(receipts[0].result.revision, 1);
  await page.getByTestId('ideas-retry').click();
  await page.getByTestId('ideas-option').nth(1).waitFor();
  assert.equal(await page.getByTestId('ideas-comparison-empty').count(), 1);
  assert.equal(saves.length, 2);
  assert.deepEqual(saves[0].scope, scope);
  assert.deepEqual(saves[1], saves[0]);
  assert.deepEqual(receipts[0], receipts[1]);
  await checkpoint('retried');

  const planned = await checkpoint('resume');
  await page.reload();
  const chosen = planned.options.find(o => o.proposal === options[1].proposal);
  await readAgain(observer);
  await observer.getByTestId('ideas-revision').filter({ hasText: '第 1 版' }).waitFor();
  assert.equal(await observerCreate.count(), 0);
  assert.equal(await observer.getByText('保存しない別タブの問い', { exact: true }).count(), 0);
  await selectOption(observer, chosen.option.option_id, 1);
  await observer.getByTestId('ideas-add-estimates').click();
  const observerEstimates = observer.getByTestId('ideas-estimates-form');
  await fill(observerEstimates, { burden: '古い版だけに入力した継続負担' });
  const selected = await selectOption(page, chosen.option.option_id, 1);
  assert.ok((await selected.innerText()).includes(chosen.test_plan.criteria));
  await page.getByTestId('ideas-add-result').click();
  const result = page.getByTestId('ideas-result-form');
  await fill(result, {
    start: '2026-12-01T09:00', end: '2026-12-04T09:00', zone: '+09:00',
    observed: '架空の5名のうち希望は0件だった。', decision: 'decline',
    reason: '返却対応が負担で、希望者もいなかった。',
    decided: '2026-12-04T13:00', reevaluate: '2027-01-15T10:00',
  });
  await fits(page);
  await page.getByTestId('ideas-save-result').click();
  const retry = page.getByTestId('ideas-retry');
  await retry.waitFor();
  assert.ok(await page.getByTestId('ideas-save-result').isDisabled());
  assert.equal(saves.length, 3);
  assert.notEqual(saves[2].request_id, saves[0].request_id);
  assert.equal(receipts[2].result.revision, 2);
  await checkpoint('decided');

  const history = await checkpoint('corrected');
  await retry.click();
  await page.getByText('保存の許可を確認できません。').waitFor();
  await page.getByTestId('ideas-revision').filter({ hasText: '第 3 版' }).waitFor();
  assert.deepEqual(saves[3], saves[2]);
  assert.deepEqual(receipts[3], { status: 'error', code: 'denied' });
  assert.ok(await page.getByTestId('ideas-add-result').isDisabled());

  const listing = page.getByTestId('ideas-comparison');
  const card = id => listing.locator('[data-testid="ideas-comparison-option"][data-option-id="' + id + '"]');
  const value = (id, field) => card(id).locator('[data-field="' + field + '"]').innerText();
  const rental = chosen.option.option_id;
  const room = history.option.option_id;
  assert.equal(await card(room).getAttribute('data-revision'), '3');
  assert.equal(await card(rental).getAttribute('data-revision'), '2');
  await readAgain(observer);
  await observer.getByTestId('ideas-revision').filter({ hasText: '第 3 版' }).waitFor();
  assert.equal(await observer.getByTestId('ideas-option-detail').getAttribute('data-revision'), '1');
  assert.equal(await observerEstimates.count(), 0);
  await selectOption(observer, rental, 2);
  await observer.getByTestId('ideas-add-estimates').click();
  assert.equal(await observerEstimates.locator('[name="burden"]').inputValue(), '');
  await observerEstimates.getByRole('button', { name: 'キャンセル' }).click();
  assert.match(await value(room, 'estimated_cost'), /未試算/);
  assert.match(await value(room, 'complaints'), /観測済み/);
  assert.match(await value(room, 'willingness_to_pay'), /未確認/);
  assert.match(await value(rental, 'estimated_cost'), /^0\s*円/);
  assert.match(await value(rental, 'expected_gross_profit'), /-2000\s*円/);
  const duration = await value(rental, 'estimated_work_time');
  assert.match(duration, /9\s*時間/);
  assert.match(duration, /2026.12.0?1/);
  assert.match(duration, /2027.0?1.0?1/);
  assert.match(await value(rental, 'recurring_burden'), /返却のたび/);
  const minutes = listing.getByTestId('ideas-minutes');
  const period = listing.getByTestId('ideas-period');
  const balance = id => value(id, 'time-balance');
  assert.equal(await period.locator('option').count(), 1);
  assert.match(await balance(room), /未試算/);
  assert.match(await balance(rental), /未入力/);
  await minutes.fill('0');
  assert.equal(await balance(rental), '不足 540 分');
  await minutes.fill('540');
  assert.equal(await balance(rental), 'ちょうど');
  await minutes.fill('541');
  assert.equal(await balance(rental), '余り 1 分');
  const priorDecision = card(rental).getByTestId('ideas-judgment');
  await card(rental).locator('summary').click();
  assert.match(await priorDecision.innerText(), /第 1 版 · 見送り/);
  await priorDecision.click();
  assert.match(await page.getByTestId('ideas-result').innerText(), /返却対応が負担/);
  assert.equal(await minutes.inputValue(), '541');
  await fits(page);

  const previous = await selectOption(page, history.option.option_id, 2);
  assert.ok((await previous.innerText()).includes(history.previous));
  await selectOption(page, chosen.option.option_id, 1);
  assert.match(await page.getByTestId('ideas-result').innerText(), /希望は0件/);
  await selectOption(page, history.option.option_id, 1);
  assert.ok(await page.getByTestId('ideas-add-result').isDisabled());
  assert.ok(await retry.isVisible());
  await fits(page);
  assert.equal(saves.length, 4);
  await checkpoint('read-only');

  // 別の案の旧版を表示したまま、仕事の第2版に対する元の受付を照合する。
  await checkpoint('restored');
  await retry.click();
  await page.getByText('保存しました · 仕事の第 2 版').waitFor();
  assert.deepEqual(saves[4], saves[2]);
  assert.deepEqual(receipts[4], receipts[2]);
  assert.equal(await retry.count(), 0);
  assert.ok(await page.getByTestId('ideas-add-result').isEnabled());
  await checkpoint('confirmed');
  await page.clock.setSystemTime(new Date('2027-01-15T00:58:00Z'));
  await page.reload();
  await selectOption(page, chosen.option.option_id, 1);
  const decision = await page.getByTestId('ideas-result').innerText();
  assert.match(decision, /返却対応が負担/);
  assert.match(decision, /希望は0件/);
  assert.match(decision, /2027.0?1.15/);
  const latest = await selectOption(page, chosen.option.option_id, 2);
  assert.ok((await latest.innerText()).includes(history.revised));
  assert.equal(await page.getByTestId('ideas-result').count(), 0);
  await page.getByTestId('ideas-add-estimates').click();
  const draft = page.getByTestId('ideas-estimates-form');
  const burden = draft.locator('[name="burden"]');
  const draftText = '時計が進む間の未保存の継続負担';
  await burden.fill(draftText);
  await card(rental).locator('summary').click();
  assert.ok(await priorDecision.isDisabled());
  assert.equal(await minutes.inputValue(), '');
  let clockRequests = 0;
  page.on('request', request => {
    if (new URL(request.url()).pathname.startsWith('/api/')) clockRequests += 1;
  });
  const due = page.getByTestId('ideas-due-review');
  assert.equal(await due.count(), 0);

  // 仕事を読み直さずに期日を迎え、時計の巻き戻しと再表示でも当時の判断を更新する。
  await page.clock.fastForward(121_000);
  await due.waitFor();
  assert.equal(await due.count(), 1);
  assert.equal(await due.getAttribute('data-option-id'), chosen.option.option_id);
  assert.equal(await due.getAttribute('data-revision'), '1');
  assert.ok(await due.isDisabled());
  assert.equal(await latest.getAttribute('data-revision'), '2');
  assert.equal(await burden.inputValue(), draftText);

  await page.clock.setSystemTime(new Date('2027-01-15T00:58:00Z'));
  await page.clock.fastForward(61_000);
  await due.waitFor({ state: 'detached' });
  await page.clock.setSystemTime(new Date('2027-01-15T01:00:10Z'));
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await due.waitFor();
  assert.ok(await due.isDisabled());
  assert.equal(await latest.getAttribute('data-revision'), '2');
  assert.equal(await burden.inputValue(), draftText);
  await draft.getByRole('button', { name: 'キャンセル' }).click();
  await fits(page);
  await due.click();
  assert.equal(await latest.getAttribute('data-revision'), '1');
  assert.ok(await page.getByTestId('ideas-result').evaluate(element => document.activeElement === element));
  assert.equal(clockRequests, 0);
  await selectOption(page, history.option.option_id, 2);
  await due.click();
  const target = page.getByTestId('ideas-option-detail');
  assert.equal(await target.getAttribute('data-option-id'), chosen.option.option_id);
  assert.equal(await target.getAttribute('data-revision'), '1');
  assert.ok((await target.innerText()).includes(chosen.proposal));
  assert.ok(!(await target.innerText()).includes(history.revised));
  assert.equal(await card(rental).getAttribute('data-revision'), '2');
  assert.match(await value(rental, 'expected_gross_profit'), /-2000\s*円/);
  assert.match(await page.getByTestId('ideas-result').innerText(), /返却対応が負担/);
  const changes = page.getByTestId('ideas-changes');
  const compare = changes.getByRole('button', { name: /最新版と比べる/ });
  const fieldChange = (name, version) => changes.locator('[data-change="' + name + '"] [data-version="' + version + '"]');
  await compare.press('Enter');
  assert.ok((await fieldChange('proposal', 1).innerText()).includes(chosen.proposal));
  assert.ok((await fieldChange('proposal', 2).innerText()).includes(history.revised));
  assert.ok((await fieldChange('estimated_cost', 1).innerText()).includes('未試算'));
  assert.match(await fieldChange('estimated_cost', 2).innerText(), /0\s*円/);
  assert.ok(!(await changes.innerText()).includes(history.latest));
  assert.equal(await target.getAttribute('data-revision'), '1');
  assert.equal(saves.length, 5);
  await fits(page);
  await page.getByTestId('ideas-add-result').click();
  assert.equal(await target.getAttribute('data-revision'), '1');
  const text = page.getByTestId('ideas-result-form').locator('[name="observed"]');
  await text.fill('再確認の入力中');
  assert.ok(await due.isDisabled());
  assert.ok(await page.getByTestId('ideas-option').first().isDisabled());
  assert.ok(await page.getByTestId('ideas-version').isDisabled());
  assert.equal(await text.inputValue(), '再確認の入力中');
  await page.getByTestId('ideas-result-form').getByRole('button', { name: 'キャンセル' }).click();
  for (const [revision, text] of [[3, history.latest], [2, history.previous]]) {
    const detail = await selectOption(page, history.option.option_id, revision);
    assert.ok((await detail.innerText()).includes(text));
    const source = page.locator('[data-testid="ideas-source"][data-source-id="' +
      history.source.source_id + '"][data-revision="' + (revision - 1) + '"]');
    const details = detail.locator('details').filter({ has: source });
    if (await details.getAttribute('open') === null) await details.locator('summary').click();
    await source.waitFor();
    assert.ok((await source.innerText()).includes(history.region));
    assert.equal(await page.getByTestId('ideas-result').count(), 0);
    assert.match(await detail.innerText(), /未確認/);
    await fits(page);
  }
  await compare.click();
  for (const [version, text] of [[2, history.previous], [3, history.latest]]) {
    const part = fieldChange('complaints', version);
    assert.ok((await part.innerText()).includes(text));
    await part.locator('summary').click();
    const citation = part.getByTestId('ideas-source');
    assert.equal(await citation.getAttribute('data-source-id'), history.source.source_id);
    assert.equal(await citation.getAttribute('data-revision'), String(version - 1));
    assert.ok((await citation.innerText()).includes(history.region));
  }
  await fits(page);
  const editEstimates = page.getByTestId('ideas-add-estimates');
  assert.equal(await editEstimates.count(), 0);
  await selectOption(page, room, 3);
  assert.equal(await changes.count(), 0);
  await editEstimates.click();
  const estimates = page.getByTestId('ideas-estimates-form');
  assert.ok(await due.isDisabled());
  assert.ok(await page.getByTestId('ideas-version').isDisabled());
  const amount = estimates.locator('[name="estimated_cost"]');
  const unit = estimates.locator('[name="estimated_cost-unit"]');
  const amountBox = await amount.boundingBox();
  const unitBox = await unit.boundingBox();
  assert.ok(amountBox.x + amountBox.width <= unitBox.x && Math.abs(amountBox.y - unitBox.y) < 2);
  await fill(estimates, {
    start: '2027-01-01T00:00', end: '2027-02-01T00:00', zone: '+09:00',
    estimated_cost: '0', 'estimated_cost-unit': '円',
    expected_gross_profit: '-351.25', 'expected_gross_profit-unit': '円',
    estimated_work_time: '2.50', 'estimated_work_time-unit': '時間', burden: '月末に在庫確認',
  });
  await page.getByTestId('ideas-save-estimates').click();
  await page.getByText('対象期間の開始・終了日時と試算の根拠を確認してください。').waitFor();
  assert.equal(saves.length, 5);
  await fill(estimates, { basis: '架空の予約 2 件を想定' });
  await readAgain(page);
  assert.equal(await amount.inputValue(), '0');
  assert.equal(await estimates.locator('[name="expected_gross_profit"]').inputValue(), '-351.25');
  assert.equal(await estimates.locator('[name="basis"]').inputValue(), '架空の予約 2 件を想定');
  const observerDetail = await selectOption(observer, rental, 1);
  await observer.getByTestId('ideas-add-result').click();
  const observerResult = observer.getByTestId('ideas-result-form');
  await fill(observerResult, { observed: '別の案の更新中に入力した結果', decision: 'change' });
  await fits(page);
  await page.getByTestId('ideas-save-estimates').click();
  await retry.waitFor();
  assert.equal(receipts[5].result.revision, 4);
  await minutes.fill('60');
  await retry.click();
  await page.getByTestId('ideas-revision').filter({ hasText: '第 4 版' }).waitFor();
  assert.equal(await minutes.inputValue(), '');
  assert.deepEqual(saves[6], saves[5]);
  assert.deepEqual(receipts[6], receipts[5]);
  assert.equal(await target.getAttribute('data-option-id'), room);
  assert.equal(await target.getAttribute('data-revision'), '4');
  assert.ok((await target.innerText()).includes('架空の予約 2 件を想定'));
  await readAgain(observer);
  await observer.getByTestId('ideas-revision').filter({ hasText: '第 4 版' }).waitFor();
  assert.equal(await observerDetail.getAttribute('data-revision'), '1');
  assert.equal(await observerResult.locator('[name="observed"]').inputValue(), '別の案の更新中に入力した結果');
  assert.equal(await observerResult.locator('[name="decision"]').inputValue(), 'change');
  assert.ok(await observer.getByTestId('ideas-version').isDisabled());
  await fits(observer);
  await observerResult.getByRole('button', { name: 'キャンセル' }).click();
  await observer.getByTestId('ideas-add-result').click();
  assert.equal(await observerResult.locator('[name="observed"]').inputValue(), '');
  await fill(observerResult, { observed: '再読に失敗したときの未保存入力' });
  let failRead = true;
  await observer.route(origin + '/api/work', route => {
    const request = route.request();
    if (request.method() !== 'POST' || request.postDataJSON()?.operation !== 'read_work') {
      unexpected.push(request.method());
      return route.abort();
    }
    if (failRead) {
      failRead = false;
      return route.fulfill({ status: 503, json: { status: 'error', code: 'unavailable' } });
    }
    return route.continue();
  });
  await readAgain(observer);
  await observer.getByText('仕事を読み込めませんでした。', { exact: true }).waitFor();
  assert.equal(await observerResult.count(), 0);
  await readAgain(observer);
  await observer.getByTestId('ideas-revision').filter({ hasText: '第 4 版' }).waitFor();
  assert.equal(await observerResult.count(), 0);
  await observer.getByTestId('ideas-add-result').click();
  assert.equal(await observerResult.locator('[name="observed"]').inputValue(), '');
  assert.equal(saves.length, 7);
  await observer.close();
  await page.reload();
  await card(room).waitFor();
  assert.equal(await card(room).getAttribute('data-revision'), '4');
  assert.match(await value(room, 'estimated_cost'), /^0\s*円/);
  assert.match(await value(room, 'expected_gross_profit'), /-351\.25\s*円/);
  assert.match(await value(room, 'estimated_work_time'), /2\.50\s*時間/);
  assert.equal(await period.locator('option').count(), 2);
  await period.selectOption({ label: await period.locator('option').filter({ hasText: '2027/02/01' }).innerText() });
  await minutes.fill('150');
  assert.equal(await balance(room), 'ちょうど');
  assert.match(await balance(rental), /対象期間が異なります/);
  await period.selectOption({ label: await period.locator('option').filter({ hasText: '2026/12/01' }).innerText() });
  assert.equal(await minutes.inputValue(), '');
  await minutes.fill('150');
  assert.match(await balance(room), /対象期間が異なります/);
  assert.equal(await balance(rental), '不足 390 分');
  assert.match(await value(room, 'recurring_burden'), /月末に在庫確認/);
  assert.match(await value(rental, 'expected_gross_profit'), /-2000\s*円/);
  await selectOption(page, room, 3);
  assert.ok(!(await target.innerText()).includes('架空の予約 2 件を想定'));
  await compare.click();
  assert.match(await fieldChange('estimated_cost', 3).innerText(), /未試算/);
  assert.match(await fieldChange('estimated_cost', 4).innerText(), /架空の予約 2 件を想定/);
  assert.equal(await changes.locator('[data-change="complaints"]').count(), 0);
  assert.equal(saves.length, 7);
  assert.equal(await editEstimates.count(), 0);
  await due.click();
  assert.match(await page.getByTestId('ideas-result').innerText(), /返却対応が負担/);
  await fits(page);
  await checkpoint('history');
  await compare.click();
  await fieldChange('proposal', 2).getByText(history.revised, { exact: true }).waitFor();
  await page.getByTestId('ideas-add-result').click();
  await fill(result, {
    start: '2027-01-12T09:00', end: '2027-01-15T09:00', zone: '+09:00',
    observed: '当初の返却方法では希望が1件だった。', decision: 'change',
    reason: '受け渡しの方法を変えて次回試す。',
    decided: '2027-01-15T10:00', reevaluate: '2027-02-01T09:00',
  });
  await page.getByTestId('ideas-save-result').click();
  await retry.waitFor();
  assert.equal(saves.length, 8);
  assert.equal(receipts[7].result.revision, 5);
  assert.deepEqual(saves[7].record.results.at(-1).option, chosen.option);
  await retry.click();
  await page.getByTestId('ideas-revision').filter({ hasText: '第 5 版' }).waitFor();
  assert.equal(await minutes.inputValue(), '');
  assert.deepEqual(saves[8], saves[7]);
  assert.deepEqual(receipts[8], receipts[7]);
  await page.reload();
  await selectOption(page, rental, 2);
  assert.equal(await page.getByTestId('ideas-result').count(), 0);
  await selectOption(page, room, 4);
  assert.equal(await page.getByTestId('ideas-result').count(), 0);
  await selectOption(page, rental, 1);
  const judgments = page.getByTestId('ideas-result');
  assert.equal(await judgments.count(), 2);
  await judgments.getByText('返却対応が負担で、希望者もいなかった。', { exact: true }).waitFor();
  await judgments.getByText('受け渡しの方法を変えて次回試す。', { exact: true }).waitFor();
  await compare.click();
  await fits(page);
  const requestsBeforeJump = clockRequests;
  await card(room).locator('summary').click();
  assert.equal(await card(room).getByTestId('ideas-judgment').count(), 2);
  for (const item of history.judgments) {
    const link = card(room).locator('[data-testid="ideas-judgment"][data-result-id="' + item.result_id + '"]');
    await link.press('Enter');
    assert.equal(await target.getAttribute('data-option-id'), room);
    assert.equal(await target.getAttribute('data-revision'), String(item.option.revision));
    const focused = target.locator('[data-result-id="' + item.result_id + '"]');
    assert.ok(await focused.evaluate(element => document.activeElement === element));
    assert.ok((await focused.innerText()).includes(item.reason));
    assert.equal(await focused.getByTestId('ideas-source').getAttribute('data-revision'), String(item.source_versions[0].revision));
  }
  await fits(page);
  await selectOption(page, rental, 1);
  await checkDueJudgments(page, history.judgments);
  assert.equal(clockRequests, requestsBeforeJump);
  await selectOption(page, rental, 1);
  await checkpoint('rechecked');
  await checkpoint('backup-ready');
  await compareTabs(browser, origin, token, chosen.option);
  await page.getByTestId('ideas-add-result').click();
  const discarded = '閲覧を失った仕事の未保存入力';
  await minutes.fill('123');
  await fill(result, { observed: discarded });
  await checkpoint('tabs-rechecked');
  await checkpoint('revoked');
  await page.getByTestId('ideas-refresh').click();
  await page.getByRole('heading', { name: 'この仕事を開けません' }).waitFor();
  for (const id of ['ideas-option', 'ideas-source', 'ideas-result', 'ideas-option-detail', 'ideas-due-review', 'ideas-due-reviews',
    'ideas-comparison', 'ideas-comparison-option', 'ideas-comparison-empty', 'ideas-changes', 'ideas-result-form',
    'ideas-minutes', 'ideas-period', 'ideas-judgment']) {
    assert.equal(await page.getByTestId(id).count(), 0);
  }
  const body = await page.locator('body').innerText();
  for (const text of [question, discarded, ...history.judgments.flatMap(item => [item.observed, item.reason])]) {
    assert.ok(!body.includes(text));
  }
  assert.equal(saves.length, 9);
  assert.deepEqual(unexpected, []);
  assert.deepEqual(errors, []);
  await context.close();
}

const browser = await chromium.launch({ executablePath: process.env.STRAIT_CHROMIUM });
try {
  await exercise(browser);
} finally {
  await browser.close();
  process.stdin.destroy();
}

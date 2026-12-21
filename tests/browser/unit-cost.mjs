// 一時キーは標準入力から受け取り、ファイルやログに残さない。
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { createInterface } from 'node:readline';
import { unitDownloads } from './unit-download.mjs';

const { chromium } = createRequire(import.meta.url)(process.env.STRAIT_PLAYWRIGHT ?? 'playwright-core');
const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const format = new Intl.NumberFormat('ja-JP');
const labels = { final: '確定', provisional: '暫定' };
const unavailable = {
  zero_receptions: '実受付が 0 件のため、単価を算出できません。',
  not_acquired: '費用または実受付件数が未取得です。',
};

async function checkpoint(event) {
  console.log(event);
  const { value, done } = await input.next();
  if (done) throw new Error('試験用サーバーが停止しました');
  return JSON.parse(value);
}

async function widthFits(page) {
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
}

async function refresh(page) {
  const button = page.getByRole('button', { name: '最新を読み込む' });
  const read = page.waitForResponse(response =>
    new URL(response.url()).pathname === '/api/work'
      && response.request().postDataJSON()?.operation === 'read_work');
  await button.click();
  assert.equal((await read).ok(), true);
  await page.locator('#refresh:enabled').waitFor();
}

function savedDraft(page, id) {
  return page.locator(`[data-testid="saved-draft"][data-artifact-id="${id}"][data-revision="1"]`);
}

async function checkLegacy(page) {
  await page.getByTestId('comparison-table').locator('tbody tr').nth(1)
    .getByText('4 件', { exact: true }).waitFor();
  assert.equal(await page.getByTestId('unit-cost').count(), 0);
}

async function checkUnitCost(page, { result, cost, receptions }) {
  const panel = page.getByTestId('unit-cost');
  const heading = panel.getByRole('heading', { name: '後期の実受付1件あたりの費用' });
  await heading.waitFor();
  if (result.state === 'calculated') {
    const amount = `${format.format(BigInt(result.quotient_yen))} 円/件`;
    await panel.getByText(amount, { exact: result.remainder_yen === '0' }).waitFor();
    await heading.locator('..').getByText(labels[result.finality], { exact: true }).waitFor();
    if (result.remainder_yen !== '0') {
      await panel.getByText('整数商', { exact: true }).waitFor();
      await panel.getByText(`余り ${result.remainder_yen} 円。`, { exact: false }).waitFor();
    }
  } else {
    await panel.getByText('算出不可', { exact: true }).waitFor();
    await panel.getByText(unavailable[result.state], { exact: true }).waitFor();
    assert.equal(await panel.getByText('円/件', { exact: false }).count(), 0);
  }
  const details = panel.getByText('単価の出典・定義・利用条件', { exact: true });
  if (!await details.locator('..').evaluate(node => node.open)) {
    await details.click();
  }
  const evidence = panel.getByTestId('evidence');
  assert.equal(await evidence.count(), 2);
  await panel.getByText(receptions.content.reception_definition, { exact: true }).waitFor();
  for (const [label, { evidence: basis, content }] of [['費用', cost], ['実受付件数', receptions]]) {
    const display = panel.getByText(label, { exact: true });
    const value = display.locator('..').locator('dd');
    const reading = content.observation;
    if (reading.state === 'measured') {
      assert.equal(await value.locator('strong').innerText(), `${format.format(BigInt(reading.value))} ${content.unit}`);
      assert.equal(await value.locator('span').innerText(), labels[reading.finality]);
    } else {
      assert.equal(await value.innerText(), '未取得');
    }
    const item = panel.locator(`[data-testid="evidence"][data-source-id="${basis.source.source_id}"][data-revision="${basis.source.revision}"]`);
    await item.getByText(basis.locator, { exact: false }).waitFor();
    await item.getByText(basis.usage_terms, { exact: false }).waitFor();
    assert.equal(await item.locator('time').first().getAttribute('datetime'), basis.acquired_at);
    const endpoint = stamp => stamp.slice(0, 16).replaceAll('-', '/').replace('T', ' ');
    const { start_at, end_at, time_zone } = basis.period;
    const period = `${endpoint(start_at)} 〜 ${endpoint(end_at)} 未満（UTC${time_zone}）`;
    await item.getByText(`資料の期間 ${period}`, { exact: true }).waitFor();
  }
  await widthFits(page);
}

const browser = await chromium.launch({ executablePath: process.env.STRAIT_CHROMIUM });
try {
  const { origin, token, legacy, fields, scope, before } = await checkpoint('open');
  const context = await browser.newContext({
    viewport: { width: 375, height: 812 }, serviceWorkers: 'block',
  });
  const unexpected = [];
  const errors = [];
  let saves = 0;
  let contradictOnce = false;
  let omitVersion = null;
  await context.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === origin) {
      if (request.method() === 'GET') return route.continue();
      if (request.method() === 'POST' && url.pathname === '/api/context') return route.continue();
      if (request.method() === 'POST' && url.pathname === '/api/work') {
        const { operation } = request.postDataJSON();
        if (operation === 'read_work') {
          if (omitVersion) {
            const response = await route.fetch({ maxRedirects: 0 });
            try {
              const body = await response.json();
              const before = body.result.drafts.length;
              body.result.drafts = body.result.drafts.filter(d => d.artifact_id !== omitVersion.artifact_id || d.revision !== omitVersion.revision);
              assert.equal(body.result.drafts.length, before - 1);
              await route.fulfill({ response, json: body });
            } finally {
              await response.dispose();
            }
            return;
          }
          if (!contradictOnce) return route.continue();
          contradictOnce = false;
          // 本人の隔離 DB は変更せず、ブラウザーに届く応答だけで同じ前期の出典版を矛盾させる。
          const response = await route.fetch({ maxRedirects: 0 });
          try {
            const body = await response.json();
            const before = body.result.sources[0];
            const draft = body.result.drafts[0];
            assert.deepEqual(draft.cited_sources[0].source, before.evidence.source);
            assert.equal(before.content.receptions.value, '8');
            assert.equal(draft.cited_content[0].receptions.value, '8');
            draft.cited_content[0].receptions.value = '9';
            await route.fulfill({ response, json: body });
          } finally {
            await response.dispose();
          }
          return;
        }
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
  const csv = unitDownloads(page, { scope, before });
  page.setDefaultTimeout(7500);
  page.on('pageerror', error => errors.push(error.name));
  try {
    await page.goto(origin + '/#token=' + token);
  } catch {
    throw new Error('試験用ページに接続できません');
  }
  await savedDraft(page, legacy).click();
  await checkLegacy(page);
  assert.equal(new URL(page.url()).hash, '');

  await checkpoint('legacy-checked');
  const provisional = await checkpoint('provisional');
  await refresh(page);
  await page.getByTestId('new-draft').click();
  await checkUnitCost(page, provisional);
  await csv.check(provisional);

  // 正常表示後の失敗でも直前の数値・明細を残さず、正常な再読込で回復できる。
  contradictOnce = true;
  await page.locator('#refresh').click();
  await page.getByRole('heading', { name: '最新の情報を読み込めませんでした' }).waitFor();
  assert.equal(contradictOnce, false);
  for (const id of ['unit-cost', 'evidence', 'comparison-table', 'saved-draft']) {
    assert.equal(await page.getByTestId(id).count(), 0);
  }
  await page.getByRole('button', { name: 'もう一度読み込む' }).click();
  await checkUnitCost(page, provisional);
  await checkpoint('provisional-checked');
  const final = await checkpoint('final');
  await refresh(page);
  await checkUnitCost(page, final);
  await csv.check(final);
  for (const [name, value] of Object.entries(fields)) await page.locator(`#${name}`).fill(value);
  await page.getByTestId('save-draft').click();
  await page.getByText('下書きを保存しました · 第 1 版', { exact: true }).waitFor();
  await checkpoint('saved');
  const version = { artifact_id: (await checkpoint('saved-meta')).saved, revision: 1 };
  await csv.check(final, version);
  await page.getByTestId('new-draft').click();
  await csv.interrupt(final, () => savedDraft(page, version.artifact_id).click());
  // 応答から選択中の版だけを除外する。最新資料と保存一覧は利用できる。
  const stopped = page.getByTestId('export-stopped');
  const unavailable = page.getByText('選んだ版を確認できません。保存済みの一覧から選び直してください。', { exact: true });
  for (const [button, operation] of [['unit-download', '単価CSVの保存'], ['report-preview', '比較データの出力']]) {
    omitVersion = version;
    await page.getByTestId(button).click();
    await unavailable.waitFor();
    assert.ok((await stopped.innerText()).includes(operation + 'を中止しました'));
    for (const id of ['unit-download', 'unit-cost', 'report-export', 'apply-latest']) {
      assert.equal(await page.getByTestId(id).count(), 0);
    }
    csv.expectCount(3);
    await savedDraft(page, legacy).click();
    await checkLegacy(page);
    assert.equal(await stopped.count(), 0);
    omitVersion = null;
    await refresh(page);
    await savedDraft(page, version.artifact_id).click();
    await checkUnitCost(page, final);
  }
  await checkpoint('saved-exported');

  const { saved, latest } = await checkpoint('corrected');
  await page.getByTestId('new-draft').click();
  await checkUnitCost(page, final);
  await csv.checkChanged(latest, () => checkUnitCost(page, latest));
  assert.match(await stopped.innerText(), /単価CSVの保存を中止しました/);
  await savedDraft(page, saved).click();
  assert.equal(await stopped.count(), 0);
  await checkUnitCost(page, final);
  await csv.check(final, version);
  await page.getByTestId('apply-latest').click();
  await checkUnitCost(page, latest);
  await csv.check(latest);
  assert.equal(await page.locator('#body').inputValue(), fields.body);
  await page.getByRole('button', { name: '保存時の資料に戻す' }).click();
  await checkUnitCost(page, final);
  await csv.check(final, version);
  await savedDraft(page, legacy).click();
  await checkLegacy(page);
  await page.getByTestId('new-draft').click();

  await checkpoint('corrected-checked');
  for (const stage of ['remainder', 'zero_receptions', 'not_acquired']) {
    const current = await checkpoint(stage);
    await refresh(page);
    await checkUnitCost(page, current);
    await csv.check(current);
    await checkpoint(stage + '-checked');
  }

  await checkpoint('revoked');
  await csv.revoke();
  assert.equal(await stopped.count(), 0);
  await page.getByRole('heading', { name: 'この仕事を開けません' }).waitFor();
  for (const id of ['unit-cost', 'evidence', 'saved-draft', 'comparison-table']) {
    assert.equal(await page.getByTestId(id).count(), 0);
  }
  assert.equal(await page.locator('#body').count(), 0);
  await widthFits(page);
  assert.equal(saves, 1);
  assert.deepEqual(unexpected, []);
  assert.deepEqual(errors, []);
  await context.close();
  csv.expectCount(9);
} finally {
  await browser.close();
  process.stdin.destroy();
}

// テスト用の一時キーは標準入力でのみ受け取る。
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

const browser = await chromium.launch({ executablePath: process.env.STRAIT_CHROMIUM, args: ['--no-proxy-server'] });
const requests = [];
const lookups = [];
const unexpectedRequests = [];
const errors = [];
const counts = '受付時の候補 2 件 ・ 出典版 2 件';
const widthFits = async page => assert.ok(await page.evaluate(() =>
  document.documentElement.scrollWidth <= window.innerWidth));

try {
  const { origin, token, scope } = await checkpoint('open');
  const context = await browser.newContext({ viewport: { width: 375, height: 812 }, serviceWorkers: 'block' });
  const page = await context.newPage();
  page.setDefaultTimeout(7500);
  page.on('pageerror', error => errors.push(error.name));
  await context.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) {
      unexpectedRequests.push('外部リクエスト');
      return route.abort();
    }
    if (request.method() === 'GET') return route.continue();
    if (request.method() === 'POST') {
      const body = request.postDataJSON();
      if (url.pathname === '/api/work' && body.operation === 'request_research') {
        requests.push(body);
        if (requests.length === 3 || requests.length === 5) return route.abort(); // 別依頼の最初の送信はサーバーにも届かない。
        if (requests.length === 1 || requests.length === 7) {
          // サーバーで確定した成功応答を、ブラウザーにだけ届かなくする。
          const response = await route.fetch({ maxRedirects: 0 });
          assert.equal((await response.json()).status, 'ok');
          return route.abort();
        }
        return route.continue();
      }
      if (url.pathname === '/api/research' && body.operation === 'read_research') {
        lookups.push(body);
        return route.continue();
      }
      if (url.pathname === '/api/context'
          || (url.pathname === '/api/work' && body.operation === 'read_work')
          || (url.pathname === '/api/contact' && body.operation === 'list_contacts')) return route.continue();
    }
    unexpectedRequests.push('対象外の操作');
    return route.abort();
  });

  try {
    await page.goto(origin + '/#token=' + token);
  } catch {
    throw new Error('試験用ページに接続できません');
  }
  const candidates = page.getByTestId('candidate-option');
  await candidates.nth(1).waitFor();
  assert.equal(await candidates.count(), 2);
  assert.equal(new URL(page.url()).hash, '');
  const desk = page.getByRole('region', { name: '追加調査', exact: true });
  const status = desk.getByRole('status');
  const alert = desk.getByRole('alert');
  const id = desk.getByLabel('受付 ID', { exact: true });
  const check = desk.getByRole('button', { name: '状態を確認' });

  const separate = desk.getByRole('button', { name: '追加調査を依頼' });
  const confirm = desk.getByRole('button', { name: '新しい受付を作成' });
  await separate.click();
  assert.equal(requests.length, 0);
  await confirm.click();
  await alert.getByText('受付を確認できませんでした。同じ条件で再試行できます。').waitFor();
  assert.equal(await id.inputValue(), '');
  await checkpoint('response-lost');
  const runId = await checkpoint('retry');
  const reload = page.getByRole('button', { name: '最新を読み込む' });
  const retry = desk.getByRole('button', { name: '同じ依頼を再試行' });
  await reload.click();
  await retry.click();
  await status.getByText('受け付けました。受付 ID で状態を確認できます。').waitFor();
  assert.equal(await id.inputValue(), runId);
  assert.equal(requests.length, 2);
  assert.deepEqual(requests[0].scope, scope);
  assert.deepEqual(requests[1], requests[0]);

  await check.click();
  await status.getByText('処理待ち', { exact: true }).waitFor();
  assert.equal(await status.getByText(/候補|出典版/).count(), 0);
  await widthFits(page);
  await checkpoint('pending');
  await checkpoint('processed');

  // 同条件の比較訂正後、画面内で更新しても意図した新規依頼は可能。
  await reload.click();
  await page.locator('#refresh:enabled').waitFor();
  assert.equal(await id.inputValue(), runId);
  assert.equal(await status.innerText(), '');
  await separate.click();
  await confirm.waitFor();
  await widthFits(page);
  await desk.getByRole('button', { name: '取り消す' }).click();
  assert.equal(await confirm.count(), 0);
  await separate.click();
  await reload.click();
  await page.locator('#refresh:enabled').waitFor();
  assert.equal(await confirm.count(), 0);
  assert.equal(requests.length, 2);
  await separate.click();
  await confirm.click();
  await retry.waitFor();
  assert.equal(requests.length, 3);
  assert.notEqual(requests[2].request_id, requests[0].request_id);
  assert.deepEqual(requests[2], { ...requests[0], request_id: requests[2].request_id });
  assert.equal(await separate.count(), 0);
  await checkpoint('not-delivered');
  await retry.click();
  await status.getByText('受け付けました。受付 ID で状態を確認できます。').waitFor();
  assert.deepEqual(requests[3], requests[2]);
  await checkpoint('accepted');
  const fresh = await checkpoint('fresh');
  assert.equal(await id.inputValue(), fresh);

  await separate.click();
  await confirm.click();
  await retry.waitFor();
  await checkpoint('undelivered-before-change');
  await checkpoint('changed');
  const previous = desk.getByRole('button', { name: '直前の ID で状態を確認' });
  const refused = alert.getByText('今回の依頼の受付を確認できません。比較条件と許可を確認してください。');
  await retry.click();
  await refused.waitFor();
  await page.locator('#refresh:enabled').waitFor();
  assert.deepEqual(requests[5], requests[4]);
  assert.equal(await id.inputValue(), '');
  assert.equal(await status.innerText(), '');
  assert.equal(lookups.length, 1);
  await widthFits(page);
  await previous.click();
  await status.getByText('処理待ち', { exact: true }).waitFor();
  assert.equal(await id.inputValue(), fresh);
  await retry.waitFor();
  const stop = desk.getByRole('button', { name: '再試行をやめる' });
  await stop.click();
  await desk.getByRole('button', { name: '取り消す' }).click();
  await retry.waitFor();
  await stop.click();
  await desk.getByRole('button', { name: 'この画面での再試行を終了' }).click();
  await separate.click();
  assert.equal(requests.length, 6);
  await checkpoint('abandoned');
  await checkpoint('create');
  await confirm.click();
  await retry.waitFor();
  assert.notEqual(requests[6].request_id, requests[4].request_id);
  assert.equal(requests[6].period.start_at, '2026-12-02T00:00:00+09:00');
  await checkpoint('lost-before-change');
  const third = await checkpoint('resume');
  await reload.click();
  await retry.click();
  await status.getByText('受け付けました。受付 ID で状態を確認できます。').waitFor();
  assert.deepEqual(requests[7], requests[6]);
  assert.equal(await id.inputValue(), third);

  await page.reload();
  await id.waitFor();
  assert.equal(await id.inputValue(), '');
  await id.fill(runId);
  await check.click();
  await status.getByText('確認完了', { exact: true }).waitFor();
  await status.getByText(counts, { exact: true }).waitFor();
  await widthFits(page);
  await checkpoint('confirmed');

  // 追加調査だけを撤回。依頼と直前の ID の再照会を別々に拒否する。
  await separate.click();
  await confirm.click();
  await refused.waitFor();
  await page.locator('#refresh:enabled').waitFor();
  assert.equal(await id.inputValue(), '');
  assert.equal(await status.innerText(), '');
  assert.equal(lookups.length, 3);
  const [reread] = await Promise.all([
    page.waitForResponse(response => {
      const request = response.request();
      return new URL(request.url()).pathname === '/api/work'
        && request.method() === 'POST' && request.postDataJSON().operation === 'read_work';
    }),
    previous.click(),
  ]);
  assert.equal((await reread.json()).status, 'ok');
  await alert.getByText('この受付を利用できません。仕事の許可と受付 ID を確認してください。').waitFor();
  assert.equal(await id.inputValue(), '');
  assert.equal(await status.getByText(/候補|出典版/).count(), 0);
  await candidates.last().click();
  assert.equal(await candidates.last().getAttribute('aria-pressed'), 'true');
  assert.equal(await candidates.count(), 2);
  await widthFits(page);

  const lookup = { operation: 'read_research', scope, run_id: runId };
  assert.equal(await previous.count(), 0);
  assert.deepEqual(lookups, [lookup, { ...lookup, run_id: fresh }, lookup, lookup]);
  assert.equal(requests.length, 9);
  assert.deepEqual(unexpectedRequests, []);
  assert.deepEqual(errors, []);
  await checkpoint('revoked');
} finally {
  await browser.close();
  process.stdin.destroy();
}

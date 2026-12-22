// 一時キーは試験用の標準入力から受け取り、出力やファイルに残さない。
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

const headings = {
  sales: '営業先の比較',
  acquisition: '自社集客の原稿',
  client_operations: '顧客向けの報告',
};

async function openSaved(page, session) {
  const { origin, token, purpose, corrected } = session;
  try {
    await page.goto(origin + '/#token=' + token);
  } catch {
    throw new Error('架空例の一時リンクを開けません');
  }
  await page.getByRole('heading', { name: headings[purpose], exact: true }).waitFor();
  assert.ok(new URL(page.url()).hash === '', '表示 URL から一時キーが除去されていません');

  const saved = page.getByTestId('saved-draft');
  await saved.first().waitFor();
  assert.equal(await saved.count(), 1, '選んだ業務の保存版が1件必要です');
  assert.ok(await saved.getAttribute('data-artifact-id') === session.artifact_id, '保存した仕事と表示が一致しません');
  assert.equal(await saved.getAttribute('data-revision'), '1');
  await saved.click();
  assert.equal(await saved.getAttribute('aria-pressed'), 'true');
  const sales = purpose === 'sales';
  const report = purpose === 'client_operations';
  assert.equal(await page.getByTestId('candidate-list').count(), sales ? 1 : 0);
  assert.equal(await page.getByTestId('comparison-table').count(), report ? 1 : 0);
  assert.equal(await page.locator('#headline').count(), purpose === 'acquisition' ? 1 : 0);
  if (sales) {
    await page.getByTestId('contact-status').filter({ hasText: /^未送信$/ }).waitFor();
    assert.equal(await page.getByTestId('archived-candidate').count(), corrected ? 1 : 0);
  }
  await checkSelection(page, session, false);
  if (corrected && !sales) {
    await page.getByTestId('apply-latest').click();
    await checkSelection(page, session, true);
    await page.getByRole('button', { name: '保存時の資料に戻す' }).click();
    await checkSelection(page, session, false);
    assert.equal(await saved.getAttribute('aria-pressed'), 'true');
  }
}

async function checkSelection(page, { purpose, sources, fields }, latest) {
  const comparison = page.locator('#comparison');
  if (purpose === 'client_operations') {
    const row = comparison.getByRole('row').filter({ has: page.getByRole('rowheader', { name: '実受付' }) });
    await row.getByRole('cell', { name: latest ? '5 件' : '4 件', exact: true }).waitFor();
    const collapsed = comparison.locator('.report-sources:not([open]) summary');
    if (await collapsed.count()) await collapsed.click();
  }
  const references = page.locator(purpose === 'sales' ? '#editor' : '#comparison').getByTestId('evidence');
  if (purpose === 'acquisition') {
    const note = latest ? '予約前に所要時間と日程変更の期限を知りたい。' : '予約前に所要時間と日程の変更方法を知りたい。';
    await references.getByText(note, { exact: true }).waitFor();
  }
  const shown = await references.evaluateAll(items => items.map(item => ({
    source_id: item.dataset.sourceId, revision: Number(item.dataset.revision),
  })));
  // 訂正例は相談メモまたは後期の集計だけを進める。前期と本文はそのまま。
  const expected = sources.map((item, index) =>
    latest && index === sources.length - 1 ? { ...item, revision: 2 } : item);
  assert.deepEqual(shown, expected);
  for (const [name, value] of Object.entries(fields)) {
    assert.ok(await page.locator(`#editor #${name}`).inputValue() === value, `保存した欄と表示が一致しません ${name}`);
  }
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    '狭い画面で横にはみ出しています');
}

const browser = await chromium.launch({ executablePath: process.env.STRAIT_CHROMIUM, args: ['--no-proxy-server'] });
try {
  const context = await browser.newContext({
    viewport: { width: 375, height: 812 }, serviceWorkers: 'block',
  });
  let origin;
  let blocked = 0;
  let pageErrors = 0;
  await context.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === origin) {
      if (request.method() === 'GET') return route.continue();
      if (request.method() === 'POST') {
        if (url.pathname === '/api/context') return route.continue();
        try {
          const operation = request.postDataJSON()?.operation;
          if ((url.pathname === '/api/work' && operation === 'read_work') ||
              (url.pathname === '/api/contact' && operation === 'list_contacts')) return route.continue();
        } catch {
          // 解析できない要求も、本文を出力せず下で遮断する。
        }
      }
    }
    blocked += 1;
    return route.abort();
  });

  for (let visit = 0; visit < 6; visit += 1) {
    const session = await checkpoint('open');
    origin = session.origin;
    const page = await context.newPage();
    page.setDefaultTimeout(7500);
    page.on('pageerror', () => { pageErrors += 1; });
    await openSaved(page, session);
    await page.close();
    assert.equal(blocked, 0, '閲覧用のローカル通信以外の要求がありました');
    assert.equal(pageErrors, 0, '試験中に画面エラーが発生しました');
    await checkpoint('visited');
  }
  await checkpoint('done');
} finally {
  await browser.close();
  process.stdin.destroy();
}

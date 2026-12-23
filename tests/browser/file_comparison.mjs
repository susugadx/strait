// 期間の選択と日別の照合は、初回に読んだ版だけを使う。
import assert from 'node:assert/strict';
import { saveProvisionalViews, saveSearchComparison } from './file_period.mjs';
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

const browser = await chromium.launch({
  executablePath: process.env.STRAIT_CHROMIUM, args: ['--disable-background-networking', '--no-proxy-server'],
});
try {
  const { origin, token, scope } = await checkpoint('open');
  const context = await browser.newContext({ viewport: { width: 375, height: 812 }, serviceWorkers: 'block' });
  const reports = [];
  const unexpected = [];
  await context.route('**/*', route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === origin) {
      if (request.method() === 'GET' && (url.pathname === '/' || url.pathname === '/favicon.ico'
        || url.pathname.startsWith('/assets/'))) return route.continue();
      if (request.method() === 'POST') {
        if (url.pathname === '/api/context'
          || (url.pathname === '/api/work' && request.postDataJSON().operation === 'read_work')) return route.continue();
        if (url.pathname === '/api/file-report') {
          reports.push(request.postDataJSON());
          return route.continue();
        }
      }
    }
    unexpected.push(request.method());
    return route.abort();
  });
  const page = await context.newPage();
  page.setDefaultTimeout(7500);
  page.on('pageerror', error => unexpected.push(error.name));
  try {
    await page.goto(origin + '/#token=' + token);
  } catch {
    throw new Error('試験用ページに接続できません');
  }
  const panel = page.getByRole('region', { name: 'ファイル取込の実績' });
  const check = panel.getByRole('button', { name: '実績を照会' });
  const field = name => panel.getByTestId('file-comparison-' + name);
  const medium = panel.getByRole('combobox', { name: '媒体', exact: true });
  await medium.selectOption('ga4');
  await check.click();
  await field('toggle').press('Enter');
  await field('after-end').fill('2020-01-16');
  await field('after-start').fill('2020-01-09');
  await field('before-end').fill('2020-01-08');
  const items = field('details');
  const labels = items.locator('bdi');
  const filter = items.getByRole('searchbox', { name: 'ページ名で絞り込む' });
  await items.getByText('全 12 件中 12 件が該当 · 1～10 件を表示').waitFor();
  assert.equal(await labels.first().textContent(), '/news');
  const news = items.locator('.file-detail-item').filter({ hasText: '/news' });
  assert.deepEqual(await news.locator('dd').allTextContents(), ['8 件', '0 件', '-8 件']);
  await news.getByRole('button').press('Enter');
  await news.getByText('0 件（確定）', { exact: true }).first().waitFor();
  await news.getByRole('button', { name: '次の日付へ' }).click();
  await news.getByText('2020-01-16', { exact: true }).waitFor();
  await items.getByRole('combobox', { name: '並び順', exact: true }).selectOption('growth');
  assert.equal(await labels.first().textContent(), '/shops');
  await items.getByRole('button', { name: '次の比較へ' }).click();
  assert.equal(await labels.count(), 2);
  await filter.fill('/help');
  await items.getByText('全 12 件中 1 件が該当', { exact: true }).waitFor();
  assert.equal(await labels.count(), 1);
  assert.deepEqual(await items.locator('dd').allTextContents(), ['0 件', '保留（明細行なし）', '保留']);
  await items.getByRole('button', { name: /help/ }).click();
  await items.getByRole('button', { name: '次の日付へ' }).click();
  await items.getByText('明細行なし', { exact: true }).waitFor();
  await items.getByText('各期 8 日目 / 全 8 日', { exact: true }).waitFor();
  const previousDate = await items.getByRole('button', { name: '前の日付へ' }).boundingBox();
  const nextDate = await items.getByRole('button', { name: '次の日付へ' }).boundingBox();
  assert.equal(previousDate.y, nextDate.y);
  const pending = items.getByText('保留（明細行なし）', { exact: true });
  assert.ok(await pending.evaluate(el => el.clientHeight <= Math.ceil(parseFloat(getComputedStyle(el).lineHeight))));
  assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth
    && document.documentElement.scrollWidth <= innerWidth));
  await filter.fill('該当なし');
  await items.getByText('全 12 件中 0 件が該当', { exact: true }).waitFor();
  assert.equal(await labels.count(), 0);
  await field('before-start').fill('2020-01-02');
  assert.equal(await items.count(), 0);
  await field('before-start').fill('2020-01-01');
  assert.equal(await filter.inputValue(), '');
  assert.equal(await labels.count(), 10);
  assert.equal(await field('views').getByText('96 件', { exact: true }).count(), 2);
  assert.deepEqual(reports.splice(0), [{ operation: 'read_file_report', scope, medium: 'ga4' }]);
  await saveProvisionalViews(page, panel, scope);
  const prior = { operation: 'read_file_report', scope, medium: 'ga4', revision: 1 };
  assert.deepEqual(reports.splice(0), [prior, prior, prior, prior, prior]);
  await medium.selectOption('search_console');
  assert.equal(await items.count(), 0);
  await check.click();
  await field('toggle').press('Enter');
  await panel.getByText('選択期間に明細行はありません。').waitFor();
  const clickWidths = () => field('clicks').locator('.file-comparison-track > span')
    .evaluateAll(bars => bars.map(bar => bar.getBoundingClientRect().width));
  await field('after-end').fill('2020-01-03');
  await field('after-start').fill('2020-01-03');
  const [small, large] = await clickWidths();
  assert.ok(small >= 1 && small < large);
  await field('after-end').fill('2020-01-04');
  await field('after-start').fill('2020-01-04');
  const [positive, zero] = await clickWidths();
  assert.ok(positive > 0);
  assert.equal(zero, 0);
  await field('after-start').fill('2020-01-02');
  await field('before-end').fill('2020-01-02');
  await panel.getByText('前期の終了日より後に後期を始めてください。').waitFor();
  assert.equal(await field('result').count(), 0);
  await field('after-end').fill('2020-01-05');
  await field('after-start').fill('2020-01-04');
  for (const [metric, expected] of [
    ['clicks', ['10 件', '8 件', '−2 件', '−20%']],
    ['impressions', ['100 件', '40 件', '−60 件']],
    ['ctr', ['10%', '20%', '+10 ポイント']],
  ]) {
    for (const text of expected) await field(metric).getByText(text, { exact: true }).waitFor();
    const bars = field(metric).locator('.file-comparison-track > span');
    assert.equal(await bars.count(), 2);
    assert.ok(await bars.evaluateAll(nodes => nodes.every(bar => bar.getBoundingClientRect().width > 0)));
  }
  assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth
    && document.documentElement.scrollWidth <= innerWidth));
  await field('after-day').selectOption('2020-01-04');
  const emptyDay = panel.getByRole('group', { name: '2020-01-04 の実績' });
  for (let attempt = 0; attempt < 2; attempt++) {
    await field('after-open-day').press('Enter');
    await emptyDay.waitFor();
    assert.ok(await emptyDay.evaluate(node => document.activeElement === node
      && node.getBoundingClientRect().top >= 0 && node.getBoundingClientRect().top < innerHeight));
  }
  const measures = emptyDay.locator('.file-report-measures dd');
  assert.deepEqual(await measures.allTextContents(), ['0 件 確定', '0 件 確定']);
  await field('after-day').selectOption('2020-01-05');
  await field('after-open-day').click();
  const day = panel.getByRole('group', { name: '2020-01-05 の実績' });
  await day.getByText('8 件', { exact: true }).waitFor();
  await day.getByText('40 件', { exact: true }).waitFor();
  await field('before-start').fill('');
  assert.equal(await field('result').count(), 0);
  await field('before-start').fill('2020-01-01');
  await field('ctr').getByText('+10 ポイント', { exact: true }).waitFor();
  const request = { operation: 'read_file_report', scope, medium: 'search_console' };
  assert.deepEqual(reports, [request]);
  await saveSearchComparison(page, panel, request, reports, checkpoint);
  assert.equal(await panel.getByTestId('file-comparison').count(), 0);
  assert.equal(await day.count(), 0);
  assert.deepEqual(unexpected, []);
  await context.close();
} finally {
  await browser.close();
  process.stdin.destroy();
}

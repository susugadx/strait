// テスト用の一時キーは起動引数やファイルに保存しない。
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

const browser = await chromium.launch({ executablePath: process.env.STRAIT_CHROMIUM });
const external = [];
const errors = [];
const writes = [];
const proposal = '電話予約の受付手順をページの冒頭にまとめる。';
const outreach = '予約案内でお困りの点を教えていただけますか。';
const widthFits = async page => assert.ok(await page.evaluate(() =>
  document.documentElement.scrollWidth <= window.innerWidth));

async function open(width, interrupt) {
  const { origin, token } = await checkpoint('open');
  const page = await browser.newPage({ viewport: { width, height: width === 375 ? 812 : 960 } });
  page.setDefaultTimeout(7500);
  page.on('pageerror', error => errors.push(error.name));
  await page.route('**/*', async route => {
    const req = route.request();
    if (new URL(req.url()).origin !== origin) {
      external.push(req.resourceType());
      return route.abort();
    }
    if (req.method() === 'POST') {
      const body = req.postDataJSON();
      if (['save_draft', 'record_contact'].includes(body.operation)) {
        writes.push(body);
        if (interrupt.delete(body.operation)) {
          // サーバー側の確定後、ブラウザーに成功応答を渡さない。
          const response = await route.fetch();
          assert.equal((await response.json()).status, 'ok');
          return route.abort();
        }
      }
    }
    return route.continue();
  });
  try {
    await page.goto(origin + '/#token=' + token);
  } catch {
    throw new Error('試験用ページに接続できません');
  }
  await page.getByTestId('candidate-option').first().waitFor();
  assert.equal(await page.getByRole('region', { name: '追加調査', exact: true }).count(), 0);
  assert.equal(new URL(page.url()).hash, '');
  await widthFits(page);
  return page;
}

async function retry(page, start, confirmation) {
  await page.getByRole('button', { name: '同じ内容で再試行' }).click();
  await confirmation.waitFor();
  await page.getByRole('button', { name: '同じ内容で再試行' }).waitFor({ state: 'hidden' });
  assert.equal(writes.length, start + 2);
  assert.deepEqual(writes[start], writes[start + 1]);
}

try {
  const first = await open(1440, new Set(['save_draft']));
  const candidates = first.getByTestId('candidate-option');
  assert.equal(await candidates.count(), 2);
  await first.locator('#proposal').fill('訂正前の手入力');
  await first.locator('#outreach').fill('訂正前の連絡メモ');
  await first.getByLabel('地域', {exact: true}).fill('');
  await checkpoint('retarget');
  await first.getByRole('button', {name: '最新を読み込む'}).click();
  await first.waitForFunction(() => document.querySelector('[name=industry]')?.value === '自転車整備');
  const detached = first.getByTestId('detached');
  await detached.locator('summary').click();
  assert.equal(await detached.getByLabel('提案').inputValue(), '訂正前の手入力');
  assert.equal(await detached.getByLabel('初回連絡文').inputValue(), '訂正前の連絡メモ');
  assert.equal(await first.getByTestId('save-draft').count(), 0);
  assert.equal(await first.getByLabel('地域', {exact: true}).inputValue(), '');
  await first.getByRole('button', {name: '比較条件に戻す'}).click();
  assert.equal(await first.getByLabel('地域', {exact: true}).inputValue(), '架空市');
  assert.equal(await candidates.count(), 2);
  await candidates.last().click();
  await first.getByText('予約の受付件数', { exact: true }).first().waitFor();
  await candidates.first().click();
  assert.equal(await first.locator('#proposal').inputValue(), '');
  assert.equal(await first.locator('#outreach').inputValue(), '');
  await first.locator('#proposal').fill(proposal);
  await first.locator('#outreach').fill(outreach);
  await candidates.last().click();
  assert.equal(await first.locator('#proposal').inputValue(), '');
  await candidates.first().click();
  assert.equal(await first.locator('#proposal').inputValue(), proposal);
  assert.equal(await first.locator('#outreach').inputValue(), outreach);
  await first.getByTestId('save-draft').click();
  await retry(first, 0, first.getByTestId('saved-draft'));
  await first.getByTestId('contact-status').filter({hasText:'未送信'}).waitFor();
  await widthFits(first);
  await first.close();

  await checkpoint('resume');
  const later = await open(375, new Set(['record_contact']));
  await later.getByLabel('地域', { exact: true }).fill('該当なし');
  assert.equal(await later.getByTestId('candidate-option').count(), 0);
  await later.getByLabel('地域', { exact: true }).fill('架空市');
  assert.equal(await later.getByTestId('candidate-option').count(), 2);
  await later.getByTestId('saved-draft').click();
  await later.getByTestId('archived-candidate').waitFor();
  assert.equal(await later.locator('#proposal').inputValue(), proposal);
  assert.equal(await later.locator('#outreach').inputValue(), outreach);
  assert.equal(await later.getByTestId('evidence').getAttribute('data-revision'), '1');
  const acquired = later.getByTestId('evidence').locator('time').first();
  const sourceId = await later.getByTestId('evidence').getAttribute('data-source-id');
  await later.getByText('出典 ID ' + sourceId, {exact: true}).waitFor();
  assert.equal(await acquired.innerText(), (await acquired.getAttribute('datetime')).replace('T', ' '));
  await later.locator('[name=contact-note]').fill('架空の接触を記録');
  await later.getByTestId('candidate-option').last().click();
  await later.getByTestId('saved-draft').click();
  assert.equal(await later.locator('[name=contact-note]').inputValue(), '架空の接触を記録');
  const note = later.locator('[name=contact-note]');
  await note.fill('𠮷'.repeat(2001));
  assert.equal(await later.getByTestId('record-contact').isDisabled(), true);
  await note.fill('𠮷'.repeat(2000));
  assert.equal(await note.inputValue(), '𠮷'.repeat(2000));
  await later.getByTestId('record-contact').click();
  const status = later.getByTestId('contact-status');
  await retry(later, 2, status.filter({hasText:'接触記録済・返信未確認'}));
  assert.equal(await later.locator('[name=contact-note]').inputValue(), '');
  for (const [kind, expected] of [
    ['no_reply', '無返信を確認'], ['no_reply', '無返信を確認'],
    ['replied', '返信あり'], ['replied', '返信あり'], ['lost', '失注'],
  ]) {
    const history = later.locator('.contact-events li');
    const count = await history.count();
    await later.locator('[name=contact-kind]').selectOption(kind);
    await later.getByTestId('record-contact').click();
    await history.nth(count).filter({hasText:expected}).waitFor();
    await status.filter({hasText:expected}).waitFor();
  }
  await later.reload();
  await later.getByTestId('saved-draft').click();
  await status.filter({hasText:'失注'}).waitFor();
  await widthFits(later);
  const id = await later.getByTestId('saved-draft').getAttribute('data-artifact-id');
  const original = later.locator(`[data-artifact-id="${id}"][data-revision="1"]`);
  await later.locator('#proposal').fill('保存前の提案メモ');
  await later.locator('#outreach').fill('保存前の初回連絡文');
  const other = await open(1440, new Set());
  await other.getByTestId('saved-draft').click();
  await other.locator('#proposal').fill('別画面での改訂');
  await other.getByTestId('save-draft').click();
  await other.locator('[data-testid=saved-draft][data-revision="2"]').waitFor();
  await other.close();
  await later.getByTestId('save-draft').click();
  await later.getByText('仕事が更新されています。', {exact:false}).waitFor();
  await later.getByRole('button', { name: '最新を読み込む' }).click();
  await later.locator('#local-proposal').waitFor();
  assert.equal(await later.locator('#proposal').inputValue(), proposal);
  assert.equal(await later.locator('#local-proposal').inputValue(), '保存前の提案メモ');
  assert.equal(await later.locator('#local-outreach').inputValue(), '保存前の初回連絡文');
  assert.equal(await later.getByTestId('save-draft').count(), 0);
  await later.locator('[data-testid=saved-draft][data-revision="2"]').click();
  assert.equal(await later.locator('#proposal').inputValue(), '別画面での改訂');
  assert.equal(await later.locator('#local-proposal').count(), 0);
  await status.filter({hasText:'未送信'}).waitFor();
  // 同じ候補、同じ提案でも別原稿として選び分けられる。
  for (const text of ['初回案A', '初回案B']) {
    await later.getByTestId('candidate-option').first().click();
    await later.locator('#proposal').fill('同じ提案');
    await later.locator('#outreach').fill(text);
    await later.getByTestId('save-draft').click();
    await later.getByTestId('saved-draft').filter({hasText:'同じ提案'}).nth(text === '初回案A' ? 0 : 1).waitFor();
  }
  const copies = later.getByTestId('saved-draft').filter({hasText:'同じ提案'});
  assert.notEqual(await copies.first().innerText(), await copies.last().innerText());
  const bodies = [];
  for (const button of await copies.all()) {
    await button.click();
    bodies.push(await later.locator('#outreach').inputValue());
  }
  assert.deepEqual(bodies.sort(), ['初回案A', '初回案B']);
  await widthFits(later);
  // 試験用サーバーが JSON 解析前に拒否した場合は同じサイズで再送し続けない。
  await later.getByTestId('candidate-option').first().click();
  await later.locator('#proposal').fill('あ'.repeat(23000));
  await later.locator('#outreach').fill(outreach);
  await later.getByTestId('save-draft').click();
  await later.getByText('入力が長すぎます。', {exact:false}).waitFor();
  assert.equal(await later.locator('#outreach').inputValue(), outreach);
  await later.locator('#proposal').fill(proposal);
  // オフライン通知後もループバック接続は使用できる。保存拒否後の閲覧を再確認する。
  await later.evaluate(() => window.dispatchEvent(new Event('offline')));
  await checkpoint('read-only');
  await later.getByTestId('save-draft').click();
  await later.getByText('この操作は許可されていません。', {exact:false}).waitFor();
  assert.equal(await later.locator('#proposal').inputValue(), proposal);
  await original.click();
  await status.filter({hasText:'失注'}).waitFor();
  assert.equal(await later.locator('#local-proposal').inputValue(), '保存前の提案メモ');
  await checkpoint('revoke');
  await later.locator('[data-testid=saved-draft][data-revision="2"]').click();
  await later.getByTestId('save-draft').click();
  await later.getByText('この仕事を開けません').waitFor();
  assert.equal(await later.getByTestId('saved-draft').count(), 0);
  assert.equal(await later.locator('textarea').count(), 0);
  assert.deepEqual(external, []);
  assert.deepEqual(errors, []);
  assert.equal(writes.length, 16);
} finally {
  await browser.close();
  process.stdin.destroy();
}

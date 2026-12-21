// 一時キーは標準入力から受け取り、ダウンロードはストリームで読む。
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { createInterface } from 'node:readline';

const { chromium } = createRequire(import.meta.url)(process.env.STRAIT_PLAYWRIGHT ?? 'playwright-core');
const cells = ['before.events', 'before.receptions', 'after.events', 'after.receptions'];
const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();

async function checkpoint(event) {
  console.log(event);
  const { value, done } = await input.next();
  if (done) throw new Error('試験用サーバーが停止しました');
  return JSON.parse(value);
}

function saved(page, id, revision) {
  return page.locator(`[data-testid="saved-draft"][data-kind="report"][data-artifact-id="${id}"][data-revision="${revision}"]`);
}

function reportRead(request) {
  return request.method() === 'POST' && new URL(request.url()).pathname === '/api/work'
    && request.postDataJSON().operation === 'read_work';
}

function contextRead(request) {
  return request.method() === 'POST' && new URL(request.url()).pathname === '/api/context';
}

async function checkSelection(root, selected) {
  const checkbox = root.getByTestId('report-cell');
  const actual = await checkbox.evaluateAll(items => items.map(item => [item.value, item.checked]));
  assert.deepEqual(actual, cells.map(cell => [cell, selected.includes(cell)]));
  await root.getByText(`全 4 件中 ${selected.length} 件を選択`, { exact: true }).waitFor();
}

async function selectCells(root, selected) {
  await checkSelection(root, cells);
  await root.getByTestId('report-all').click();
  await checkSelection(root, []);
  assert.equal(await root.getByTestId('report-preview').isDisabled(), true);
  for (const cell of [...selected].reverse()) {
    await root.locator(`[data-testid="report-cell"][value="${cell}"]`).check();
  }
  await checkSelection(root, selected);
}

async function openPreview(root, expected, revision) {
  await root.getByTestId('report-preview').click();
  const preview = root.getByTestId('report-preview-content');
  await preview.getByRole('heading', {
    name: `プレビュー · 第 ${revision} 版 · 全 4 件中 ${expected.rows.length} 件`, exact: true,
  }).waitFor();
  const rows = preview.getByTestId('report-row');
  assert.deepEqual(await rows.evaluateAll(items => items.map(item => item.dataset.cell)),
    expected.rows.map(row => row.cell));
  for (const { cell, text } of expected.rows) {
    await preview.locator(`[data-testid="report-row"][data-cell="${cell}"]`)
      .getByText(text, { exact: true }).waitFor();
  }
  await preview.locator('canvas').waitFor();
  return preview;
}

async function download(page, button, filename) {
  const arrived = page.waitForEvent('download');
  await button.click();
  const file = await arrived;
  assert.equal(file.suggestedFilename(), filename);
  const stream = await file.createReadStream();
  const chunks = [];
  for await (const chunk of stream) chunks.push(chunk);
  return Buffer.concat(chunks);
}

async function comparePng(canvas, png) {
  assert.ok(png.length > 24 && png.subarray(0, 8).equals(Buffer.from('89504e470d0a1a0a', 'hex')));
  assert.equal(png.toString('ascii', 12, 16), 'IHDR');
  const actual = await canvas.evaluate(async (visible, encoded) => {
    const { width, height } = visible;
    const bytes = Uint8Array.from(atob(encoded), char => char.charCodeAt(0));
    const image = await createImageBitmap(new Blob([bytes], { type: 'image/png' }));
    try {
      if (image.width !== width || image.height !== height) return { width, height, equal: false };
      const copy = new OffscreenCanvas(width, height).getContext('2d');
      copy.drawImage(image, 0, 0);
      const before = visible.getContext('2d').getImageData(0, 0, width, height).data;
      const after = copy.getImageData(0, 0, width, height).data;
      const nonblank = before.some((value, index) => value !== before[index % 4]);
      return { width, height, equal: nonblank && before.every((value, index) => value === after[index]) };
    } finally {
      image.close();
    }
  }, png.toString('base64'));
  assert.equal(actual.width, png.readUInt32BE(16));
  assert.equal(actual.height, png.readUInt32BE(20));
  assert.equal(actual.equal, true, 'PNGの表示とプレビューの画素が一致しません');
  return { ...actual, fingerprint: createHash('sha256').update(png).digest('hex') };
}

async function exportFiles(page, root, expected) {
  const csv = await download(page, root.getByTestId('report-csv'), 'strait-report.csv');
  assert.ok(csv.equals(Buffer.from(expected.csv, 'utf8')), 'CSVの明細が専用MCPの引用と一致しません');
  const png = await download(page, root.getByTestId('report-png'), 'strait-report.png');
  return comparePng(root.getByTestId('report-preview-content').locator('canvas'), png);
}

// 本物の読取結果の引渡し、または画像変換のコールバックだけを遅らせる。
async function delayResult(page, mode) {
  await page.evaluate(mode => {
    if (mode === 'read') {
      const original = Response.prototype.json;
      Response.prototype.json = async function () {
        const value = await original.call(this);
        if (new URL(this.url).pathname === '/api/work') {
          Response.prototype.json = original;
          await new Promise(resolve => { window.finishExport = resolve; });
        }
        return value;
      };
    } else {
      const original = HTMLCanvasElement.prototype.toBlob;
      HTMLCanvasElement.prototype.toBlob = function (callback, ...args) {
        HTMLCanvasElement.prototype.toBlob = original;
        original.call(this, blob => { window.finishExport = () => callback(blob); }, ...args);
      };
    }
  }, mode);
}

async function interruptExport(page, root, artifact, mode) {
  await delayResult(page, mode);
  await root.getByTestId(mode === 'read' ? 'report-csv' : 'report-preview').click();
  await page.waitForFunction(() => typeof window.finishExport === 'function');
  await saved(page, artifact, 1).click();
  await page.evaluate(async () => {
    window.finishExport();
    delete window.finishExport;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
  await checkSelection(root, cells);
  assert.equal(await root.getByTestId('report-preview-content').count(), 0);
}

// 報告版を固定したまま、読取と処理が残る時点で選択だけを変える。
async function changeDuringRead(page, root, expected) {
  for (const action of ['csv', 'png', 'preview']) {
    await delayResult(page, 'read');
    await root.getByTestId('report-' + action).click();
    await page.waitForFunction(() => typeof window.finishExport === 'function');
    const first = root.getByTestId('report-cell').first();
    await first.uncheck();
    await checkSelection(root, cells.slice(1));
    await page.evaluate(async () => {
      window.finishExport();
      delete window.finishExport;
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    });
    await checkSelection(root, cells.slice(1));
    assert.equal(await root.getByTestId('report-preview-content').count(), 0);
    assert.equal(await root.getByTestId('report-preview').isEnabled(), true);
    await first.check();
    if (action === 'csv') await openPreview(root, expected, 1);
  }
}

async function selectVersion(page, root, artifact, revision, expected) {
  await saved(page, artifact, revision).click();
  if (await root.getByTestId('report-preview-content').count()) {
    throw new Error('版を切り替えた後に古いプレビューが残っています');
  }
  await selectCells(root, expected.rows.map(row => row.cell));
  return openPreview(root, expected, revision);
}

const browser = await chromium.launch({ executablePath: process.env.STRAIT_CHROMIUM });
try {
  const initial = await checkpoint('open');
  const context = await browser.newContext({ acceptDownloads: true, serviceWorkers: 'block' });
  const page = await context.newPage();
  if (!initial.all) await page.setViewportSize({ width: 375, height: 812 });
  page.setDefaultTimeout(7500);
  const unexpectedRequests = [];
  const errors = [];
  let downloads = 0;
  page.on('download', () => { downloads += 1; });
  page.on('pageerror', error => errors.push(error.name));
  await context.route('**/*', route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === initial.origin && (request.method() === 'GET'
      || reportRead(request) || contextRead(request))) return route.continue();
    unexpectedRequests.push(request.method());
    return route.abort();
  });
  try {
    await page.goto(initial.origin + '/#token=' + initial.token);
  } catch {
    throw new Error('試験用ページに接続できません');
  }
  await saved(page, initial.artifact, 1).waitFor();
  assert.equal(new URL(page.url()).hash, '');
  assert.equal(await page.getByTestId('saved-draft').count(), 1);
  const root = page.getByTestId('report-export');
  await page.getByTestId('new-draft').click();
  assert.equal(await root.count(), 0);
  await saved(page, initial.artifact, 1).click();
  await page.locator('#body').fill('比較ファイルに含めない編集中の架空本文');

  let full;
  if (initial.all) {
    await checkSelection(root, cells);
    const preview = await openPreview(root, initial.all, 1);
    await root.getByTestId('report-cell').first().uncheck();
    await preview.waitFor({ state: 'detached' });
    assert.equal(await root.getByTestId('report-csv').count(), 0);
    await root.getByTestId('report-cell').first().check();
    await openPreview(root, initial.all, 1);
    await changeDuringRead(page, root, initial.all);
    await openPreview(root, initial.all, 1);
    assert.equal(downloads, 0);
    full = await exportFiles(page, root, initial.all);
    await root.getByTestId('report-edit').click();
    await preview.waitFor({ state: 'detached' });
    await checkSelection(root, cells);
  }
  const selected = initial.selected.rows.map(row => row.cell);
  await selectCells(root, selected);
  const original = await openPreview(root, initial.selected, 1);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  const initialImage = await exportFiles(page, root, initial.selected);
  if (full) {
    assert.equal(full.width, initialImage.width);
    assert.ok(full.height > initialImage.height, '選択を減らした比較図の高さが縮まりません');
  }
  await root.getByTestId('report-edit').click();
  await original.waitFor({ state: 'detached' });
  await checkSelection(root, selected);
  await checkpoint('original-exported');

  const corrected = await checkpoint('corrected');
  await page.locator('#refresh').click();
  await saved(page, initial.artifact, 2).waitFor();
  assert.equal(await page.getByTestId('saved-draft').count(), 2);
  await selectVersion(page, root, initial.artifact, 2, corrected.revised);
  const revisedImage = await exportFiles(page, root, corrected.revised);
  assert.notEqual(initialImage.fingerprint, revisedImage.fingerprint);
  await interruptExport(page, root, initial.artifact, 'read');
  await saved(page, initial.artifact, 2).click();
  await interruptExport(page, root, initial.artifact, 'png');
  await saved(page, initial.artifact, 2).click();
  await selectVersion(page, root, initial.artifact, 1, corrected.original);
  await exportFiles(page, root, corrected.original);
  // 追加の1件は当該保存操作の認可取引まで完了させ、応答の引渡しだけを止める。
  const format = initial.all ? 'png' : 'csv';
  const button = root.getByTestId('report-' + format);
  await delayResult(page, 'read');
  await checkpoint('ready');
  await checkpoint('saving');
  const pending = download(page, button, 'strait-report.' + format);
  await page.waitForFunction(() => typeof window.finishExport === 'function');
  assert.equal(downloads, initial.all ? 8 : 6);
  await checkpoint('corrected-exported');

  await checkpoint('revoked');
  await page.evaluate(() => {
    window.finishExport();
    delete window.finishExport;
  });
  const allowed = await pending;
  if (format === 'png') {
    await comparePng(root.getByTestId('report-preview-content').locator('canvas'), allowed);
  } else {
    assert.ok(allowed.equals(Buffer.from(corrected.original.csv, 'utf8')));
  }
  // 撤回中または確定後に押した同じボタンでは、前の許可を再利用できない。
  const before = downloads;
  const denial = page.waitForResponse(async response => {
    const request = response.request();
    return (reportRead(request) || contextRead(request)) && (await response.json()).code === 'denied';
  });
  await button.click();
  await denial;
  await page.getByRole('heading', { name: 'この仕事を開けません' }).waitFor();
  for (const id of ['report-export', 'report-preview-content', 'report-csv', 'report-png', 'saved-draft', 'comparison-table']) {
    assert.equal(await page.getByTestId(id).count(), 0);
  }
  assert.equal(await page.locator('canvas, #body').count(), 0);
  await context.close();
  assert.equal(before, initial.all ? 9 : 7);
  assert.equal(downloads, before);
  assert.deepEqual(unexpectedRequests, []);
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
  process.stdin.destroy();
}

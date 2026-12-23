import assert from 'node:assert/strict';
import { comparePng, download } from './downloads.mjs';

const columns = [
  '事業ID', '目的', '仕事ID', '媒体', '出典ID', '出典版', '対象', '地域', '取得日時（UTC）', '利用開始日時（UTC）',
  '時期', '開始日（UTC・含む）', '終了日（UTC・含む）', '日付（UTC）', '行種別', '指標', '明細名',
  '状態', '理由', '値', '率の分子', '率の分母',
];

function checkCsv(file, scope, medium, version, available, expected, provisional = false) {
  const search = medium === 'search_console';
  const source = '00000000-0000-4000-8000-000000000' + (search ? '389' : provisional ? '38a' : '387');
  const day = search ? (version === 1 ? '06' : '07') : provisional ? '17' : '04';
  const acquired = '2020-01-' + day + 'T00:00:00.000000Z';
  const prefix = [scope.business_id, 'acquisition', scope.work_id, medium, source, String(version),
    'example', 'JP', acquired, available];

  // 順序も含めて照合する。この架空入力中の引用が必要な値は1種類。
  const lines = file.toString('utf8').split('\r\n');
  assert.equal(lines.pop(), '');
  assert.deepEqual(lines.shift().split(','), columns);
  assert.deepEqual(lines, expected.map(row => {
    const cells = [...prefix, ...row];
    assert.equal(cells.length, columns.length);
    return cells.map(cell => cell === '/info,"JP"' ? '"/info,""JP"""' : cell).join(',');
  }));
}

function expectedSearch(last) {
  const rows = [];
  for (const [phase, start, end, clicks, impressions, firstClicks, firstImpressions] of [
    ['前期', '2020-01-01', '2020-01-02', '10', '100', '1', '2'],
    ['後期', '2020-01-04', '2020-01-05', last, '40', '0', '0'],
  ]) {
    const period = [phase, start, end];
    const metrics = [
      ['クリック数', clicks, firstClicks, phase === '前期' ? '9' : last],
      ['検索の表示回数', impressions, firstImpressions, phase === '前期' ? '98' : '40'],
    ];
    for (const [name, total] of metrics) {
      rows.push([...period, '', '期間総計', name, '', 'confirmed', '', total, '', '']);
    }
    rows.push([...period, '', '期間総計', 'クリック率', '', 'confirmed', '', '', clicks, impressions]);
    for (const date of [start, end]) {
      for (const [name, , first, second] of metrics) {
        const count = date === start ? first : second;
        rows.push([...period, date, '日別総計', name, '', 'confirmed', '', count, '', '']);
      }
    }
  }
  return rows;
}

function expectedViews() {
  const rows = [];
  for (const [phase, date, value] of [['前期', '2020-01-01', '12'], ['後期', '2020-01-02', '0']]) {
    const period = [phase, date, date];
    rows.push([...period, '', '期間総計', 'ページ閲覧数', '', 'confirmed', '', value, '', ''],
      [...period, date, '日別総計', 'ページ閲覧数', '', 'confirmed', '', value, '', '']);
    if (phase === '前期') {
      const labels = Array.from({ length: 21 }, (_, i) => '/page-' + i).sort();
      for (const label of labels) {
        rows.push([...period, date, '明細', 'ページ閲覧数', label, 'confirmed', '', '0', '', '']);
      }
    }
  }
  return rows;
}

async function previewVersion(page, button, version) {
  const [response] = await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname === '/api/file-report'),
    button('preview').click(),
  ]);
  const { result } = await response.json();
  assert.equal(result.report.revision, version);
  return result.available_at;
}

export async function saveProvisionalViews(page, panel, scope) {
  const field = id => panel.getByTestId('file-comparison-' + id);
  const button = id => panel.getByTestId('period-' + id);
  const version = panel.getByRole('combobox', { name: '照会する版', exact: true });
  await version.selectOption('specified');
  await panel.getByLabel('版番号', { exact: true }).fill('1');
  await panel.getByRole('button', { name: '実績を照会' }).click();
  await field('toggle').click();
  const [a, b, c, d] = ['2020-01-01', '2020-01-02', '2020-01-03', '2020-01-04'];
  await field('after-end').fill(d);
  await field('after-start').fill(c);
  await field('before-end').fill(b);
  const available = await previewVersion(page, button, 1);
  const file = await download(page, button('csv'), 'strait-periods.csv');
  const before = ['前期', a, b];
  const after = ['後期', c, d];
  checkCsv(file, scope, 'ga4', 1, available, [
    [...before, '', '期間総計', 'ページ閲覧数', '', 'pending', 'no-day|no-metric', '', '', ''],
    [...before, a, '日別総計', 'ページ閲覧数', '', 'no-day', '', '', '', ''],
    [...before, b, '日別総計', 'ページ閲覧数', '', 'no-metric', '', '', '', ''],
    [...before, b, '明細', 'ページ閲覧数', '/info,"JP"', 'provisional', '', '2', '', ''],
    [...after, '', '期間総計', 'ページ閲覧数', '', 'pending', 'missing|provisional', '', '', ''],
    [...after, c, '日別総計', 'ページ閲覧数', '', 'missing', '', '', '', ''],
    [...after, d, '日別総計', 'ページ閲覧数', '', 'provisional', '', '0', '', ''],
  ], true);

  // 実際の許可応答を受けた後、同じ版の明細が食い違う状況だけを模擬する。
  // 総計のない日のため、変更後も明細値は単独で妥当。
  let extra = 0;
  const count = () => { extra++; };
  page.on('download', count);
  try {
    await page.evaluate(() => {
      const json = Response.prototype.json;
      Response.prototype.json = async function () {
        const data = await json.call(this);
        if (new URL(this.url).pathname === '/api/file-report') {
          Response.prototype.json = json;
          const report = data.result.report;
          const cell = report.days.find(row => row.day === '2020-01-02').details[0].cell;
          window.originalPeriodDetail = [report.medium, report.revision, cell.value];
          cell.value = '3';
        }
        return data;
      };
    });
    await button('csv').click();
    await panel.getByText('実績を表示できません。', { exact: true }).waitFor();
    assert.deepEqual(await page.evaluate(() => window.originalPeriodDetail), ['ga4', 1, '2']);
    assert.equal(await field('result').count(), 0);
    assert.equal(await button('csv').count(), 0);
    const [again] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === '/api/file-report'),
      panel.getByRole('button', { name: '実績を照会' }).click(),
    ]);
    const { report } = (await again.json()).result;
    assert.equal(report.revision, 1);
    assert.equal(report.days.find(row => row.day === b).details[0].cell.value, '2');
    await field('toggle').waitFor();
    assert.equal(extra, 0);
  } finally {
    page.off('download', count);
  }
  await version.selectOption('latest');
}

async function holdAuthorizedRead(page, button) {
  await page.evaluate(() => {
    const json = Response.prototype.json;
    Response.prototype.json = async function () {
      const data = await json.call(this);
      if (new URL(this.url).pathname === '/api/file-report') {
        Response.prototype.json = json;
        await new Promise(resolve => { window.resumePeriodSave = resolve; });
      }
      return data;
    };
  });
  await button.click();
  await page.waitForFunction(() => typeof window.resumePeriodSave === 'function');
  return () => page.evaluate(() => {
    window.resumePeriodSave();
    delete window.resumePeriodSave;
  });
}

export async function saveSearchComparison(page, panel, request, reports, checkpoint) {
  const button = id => panel.getByTestId('period-' + id);
  let downloads = 0;
  page.on('download', () => { downloads++; });
  const available = await previewVersion(page, button, 1);
  await panel.getByText(/全 14 行（うち明細 0 件）/).waitFor();
  assert.deepEqual(reports[1], { ...request, revision: 1 });
  await checkpoint('before-correction');
  await checkpoint('corrected');
  const data = await download(page, button('csv'), 'strait-periods.csv');
  checkCsv(data, request.scope, 'search_console', 1, available, expectedSearch('8'));
  const png = await download(page, button('png'), 'strait-periods.png');
  const image = await comparePng(button('export').locator('canvas'), png);
  assert.deepEqual([image.width, image.height], [2000, 1300]);

  // 実際の保存用応答がブラウザーに届いてから、アプリに渡るまでに期間を切り替える。
  const releaseOld = await holdAuthorizedRead(page, button('csv'));
  const start = panel.getByTestId('file-comparison-before-start');
  await start.fill('');
  assert.equal(await button('csv').count(), 0);
  await start.fill('2020-01-01');
  await releaseOld();
  await button('preview').click();
  await button('csv').waitFor();
  assert.equal(downloads, 2);

  // 訂正前の保存を終え、指定版で開き直した第2版も同じ期間で照合する。
  const releaseVersion = await holdAuthorizedRead(page, button('csv'));
  await panel.getByRole('combobox', { name: '照会する版', exact: true }).selectOption('specified');
  assert.equal(await button('csv').count(), 0);
  await releaseVersion();
  await panel.getByLabel('版番号', { exact: true }).fill('2');

  async function reopenCorrection() {
    await panel.getByRole('button', { name: '実績を照会' }).click();
    const field = id => panel.getByTestId('file-comparison-' + id);
    await field('toggle').click();
    await field('after-end').fill('2020-01-05');
    await field('after-start').fill('2020-01-04');
    await field('before-end').fill('2020-01-02');
    return previewVersion(page, button, 2);
  }
  const correctedAt = await reopenCorrection();
  assert.equal(downloads, 2);
  const corrected = await download(page, button('csv'), 'strait-periods.csv');
  checkCsv(corrected, request.scope, 'search_console', 2, correctedAt, expectedSearch('4'));

  const releaseMedium = await holdAuthorizedRead(page, button('csv'));
  const medium = panel.getByRole('combobox', { name: '媒体', exact: true });
  await medium.selectOption('ga4');
  assert.equal(await button('csv').count(), 0);
  await releaseMedium();
  await medium.selectOption('search_console');
  assert.equal(await reopenCorrection(), correctedAt);
  assert.equal(downloads, 3);

  // 直前の照会を許可した後に撤回。処理中の保存だけ完了し、次の操作では再照会が必要。
  const approved = await holdAuthorizedRead(page, button('csv'));
  await checkpoint('checked');
  await checkpoint('revoked');
  const arrived = page.waitForEvent('download');
  await approved();
  const accepted = await arrived;
  assert.equal(accepted.suggestedFilename(), 'strait-periods.csv');
  const stream = await accepted.createReadStream();
  const parts = [];
  for await (const chunk of stream) parts.push(chunk);
  assert.deepEqual(Buffer.concat(parts), corrected);
  await button('csv').click();
  await panel.getByText('実績を表示できません。', { exact: true }).waitFor();
  assert.equal(downloads, 4);
  assert.equal(reports.length, 15);
  for (const read of reports.slice(1, 7)) assert.deepEqual(read, { ...request, revision: 1 });
  for (const read of reports.slice(7)) assert.deepEqual(read, { ...request, revision: 2 });
}

export async function savePageDetails(page, panel, scope, available) {
  const region = panel.getByRole('group', { name: '2020-01-01 の実績' });
  await region.getByRole('button', { name: '次の明細' }).click();
  await region.getByText('明細 21～21 / 21 件', { exact: true }).waitFor();
  const comparison = panel.getByTestId('file-comparison-details');
  const filter = comparison.getByRole('searchbox', { name: 'ページ名で絞り込む' });
  await filter.fill('/page-18');
  await comparison.getByText('全 21 件中 1 件が該当', { exact: true }).waitFor();
  assert.deepEqual(await comparison.locator('bdi').allTextContents(), ['/page-18']);
  await panel.getByTestId('period-preview').click();
  await panel.getByText(/全 25 行（うち明細 21 件）/).waitFor();
  // プレビューの後に絞り込みを変えても、両期間の全行という保存範囲は変わらない。
  await filter.fill('該当なし');
  await comparison.getByText('全 21 件中 0 件が該当', { exact: true }).waitFor();
  await panel.getByTestId('period-export').getByText(/全 25 行（うち明細 21 件）/).waitFor();
  const file = await download(page, panel.getByTestId('period-csv'), 'strait-periods.csv');
  checkCsv(file, scope, 'ga4', 1, available, expectedViews());
}

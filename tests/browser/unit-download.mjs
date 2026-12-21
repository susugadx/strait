import assert from 'node:assert/strict';

const columns = [
  '事業ID', '目的', '仕事ID', '根拠', '報告ID', '報告版',
  '前期出典ID', '前期出典版', '後期出典ID', '後期出典版', '対象ID',
  '開始日時（以上）', '終了日時（未満）', 'UTCオフセット',
  '費用出典ID', '費用出典版', '費用所在', '費用取得日時', '費用公開日時', '費用利用条件',
  '費用明細の受付定義', '費用単位', '費用状態', '費用値', '費用確度',
  '受付出典ID', '受付出典版', '受付所在', '受付取得日時', '受付公開日時', '受付利用条件',
  '受付明細の受付定義', '受付単位', '受付状態', '受付値', '受付確度',
  '結果状態', '整数商（円）', '余り（円）', '結果確度',
];

function isWorkRead(request) {
  return request.method() === 'POST' && new URL(request.url()).pathname === '/api/work'
    && request.postDataJSON()?.operation === 'read_work';
}

function measureCells(basis) {
  const { evidence, content } = basis;
  const observation = content.observation;
  return [
    evidence.source.source_id, evidence.source.revision, evidence.locator, evidence.acquired_at,
    evidence.published_at, evidence.usage_terms, content.reception_definition, content.unit,
    observation.state, observation.value, observation.finality,
  ];
}

function csvRow(cells) {
  return cells.map(cell => {
    const value = String(cell ?? '');
    return /[",\r\n]/.test(value) ? '"' + value.replaceAll('"', '""') + '"' : value;
  }).join(',') + '\r\n';
}

function expectedCsv(scope, before, after, unitCost, saved) {
  const { cost, receptions, result } = unitCost;
  const period = receptions.evidence.period;
  return csvRow(columns) + csvRow([
    scope.business_id, scope.purpose, scope.work_id, saved ? '保存時' : '最新',
    saved?.artifact_id, saved?.revision, before.source_id, before.revision, after.source_id, after.revision,
    receptions.content.subject_id, period.start_at, period.end_at, 'UTC' + period.time_zone,
    ...measureCells(cost), ...measureCells(receptions),
    result.state, result.quotient_yen, result.remainder_yen, result.finality,
  ]);
}

export function unitDownloads(page, { scope, before }) {
  const button = page.getByRole('button', { name: '単価CSVを保存', exact: true });
  const pending = page.getByText('閲覧許可と資料を確認しています…', { exact: true });
  let reads = 0;
  let downloads = 0;
  page.on('request', request => { if (isWorkRead(request)) reads += 1; });
  page.on('download', () => { downloads += 1; });

  function nextRead() {
    return page.waitForResponse(response => isWorkRead(response.request()));
  }

  async function checkRead(response, { after, ...unitCost }, saved) {
    assert.deepEqual(response.request().postDataJSON(), { operation: 'read_work', scope });
    const body = await response.json();
    assert.equal(body.status, 'ok');
    assert.deepEqual(body.result.scope, scope);
    const report = saved ? body.result.drafts.find(draft =>
      draft.artifact_id === saved.artifact_id && draft.revision === saved.revision) : body.result;
    assert.ok(report, '保存時の報告版を再照会できません');
    const sources = saved ? report.cited_sources : report.sources.map(source => source.evidence);
    assert.deepEqual(sources.map(evidence => evidence.source), [before, after]);
    assert.deepEqual(report.unit_cost, unitCost);
  }

  async function check(expected, saved) {
    const initialReads = reads;
    const initialDownloads = downloads;
    const [response, file] = await Promise.all([nextRead(), page.waitForEvent('download'), button.click()]);
    await checkRead(response, expected, saved);
    assert.equal(file.suggestedFilename(), 'strait-unit-cost.csv');
    const chunks = [];
    for await (const chunk of await file.createReadStream()) chunks.push(chunk);
    assert.ok(Buffer.concat(chunks).equals(Buffer.from(
      expectedCsv(scope, before, expected.after, expected, saved), 'utf8',
    )), '単価CSVの見出しまたは1行のデータが、専用MCPで照合した値と一致しません');
    await page.getByText('ブラウザーのダウンロード履歴で保存結果を確認してください。', { exact: true }).waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    assert.equal(reads, initialReads + 1);
    assert.equal(downloads, initialDownloads + 1);
  }

  async function interrupt(expected, switchSelection) {
    const initialReads = reads;
    const initialDownloads = downloads;
    // HTTP の実際の応答はそのまま使い、JSON の引渡しだけを選択切替の後まで待つ。
    await page.evaluate(() => {
      const original = Response.prototype.json;
      Response.prototype.json = async function () {
        const value = await original.call(this);
        if (new URL(this.url).pathname === '/api/work') {
          Response.prototype.json = original;
          await new Promise(resolve => { window.finishUnitRead = resolve; });
        }
        return value;
      };
    });
    const [response] = await Promise.all([nextRead(), button.click()]);
    await page.waitForFunction(() => typeof window.finishUnitRead === 'function');
    await pending.waitFor();
    assert.equal(await button.isDisabled(), true);
    await switchSelection();
    await pending.waitFor({ state: 'hidden' });
    assert.equal(await button.isEnabled(), true);
    await page.evaluate(async () => {
      window.finishUnitRead();
      delete window.finishUnitRead;
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    });
    await checkRead(response, expected);
    assert.equal(reads, initialReads + 1);
    assert.equal(downloads, initialDownloads, '照会中に資料の名義を切り替えると保存されます');
  }

  async function checkChanged(expected, observeChange) {
    const initialDownloads = downloads;
    const [response] = await Promise.all([nextRead(), button.click()]);
    await checkRead(response, expected);
    await observeChange();
    assert.equal(downloads, initialDownloads, '表示後に最新の資料が訂正されると保存されます');
  }

  async function revoke() {
    const initialDownloads = downloads;
    const [response] = await Promise.all([nextRead(), button.click()]);
    assert.deepEqual(response.request().postDataJSON(), { operation: 'read_work', scope });
    assert.deepEqual(await response.json(), { status: 'error', code: 'denied' });
    await page.getByRole('heading', { name: 'この仕事を開けません' }).waitFor();
    assert.equal(await button.count(), 0);
    assert.equal(downloads, initialDownloads, '許諾を撤回した後も保存されます');
  }

  return {
    check, interrupt, checkChanged, revoke,
    expectCount: expected => assert.equal(downloads, expected),
  };
}

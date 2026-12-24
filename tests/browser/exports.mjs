// 一時キーは標準入力から受け取り、ダウンロードはストリームで読む。
import assert from 'node:assert/strict';
import { comparePng, download } from './downloads.mjs';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { createInterface } from 'node:readline';

const { chromium } = createRequire(import.meta.url)(process.env.STRAIT_PLAYWRIGHT ?? 'playwright-core');
const cells = ['before.events', 'before.receptions', 'after.events', 'after.receptions'];
const reportFixtures = new URL('../../crates/strait-contract/tests/fixtures/report/', import.meta.url);
function reportFixture(name) {
  return JSON.parse(readFileSync(new URL(name + '.json', reportFixtures), 'utf8'));
}
const reportDraft = reportFixture('draft');
const beforeReport = reportFixture('before');
const reportSections = [['body', '報告文'], ['uncertainties', '未確定事項'], ['next_steps', '次の確認事項']];
const bothDecreased = ['減少', '減少', 'イベントも実受付も減りました。原因は未確定です。'];
const reportAssessments = {
  after: bothDecreased, corrected: bothDecreased, zero: bothDecreased,
  steady_receptions: ['減少', '不変', '実受付は変わっていません。計測経路を点検してください。'],
  unchanged: ['不変', '不変', 'イベントも実受付も件数に変化はありません。'],
  unavailable: ['減少', '不明', '未取得の値があります。確認できるまで判断を保留します。'],
};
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

async function openWork(page, { origin, token }) {
  try {
    await page.goto(origin + '/#token=' + token);
  } catch {
    throw new Error('試験用ページに接続できません');
  }
}

async function openReportBody(page, scope, artifact, revision, draft) {
  const toggle = page.getByTestId('report-body-toggle');
  const preview = page.getByTestId('report-body-content');
  assert.equal(await preview.count(), 0);
  const read = page.waitForResponse(response => reportRead(response.request()));
  await toggle.click();
  assert.deepEqual((await read).request().postDataJSON().scope, scope);
  await preview.waitFor();
  for (const [field, heading] of reportSections) {
    await preview.getByRole('heading', { name: heading, exact: true }).waitFor();
    assert.equal(await preview.getByTestId('report-body-' + field).textContent(), draft[field]);
  }
  assert.deepEqual(await preview.getByTestId('report-body-identifiers').locator('dd').allTextContents(), [
    scope.work_id, `${artifact} · 第 ${revision} 版`,
  ]);
  const periods = preview.getByTestId('report-body-period');
  assert.deepEqual(await periods.evaluateAll(items => items.map(item => item.dataset.phase)), ['before', 'after']);
  for (const [index, source] of [draft.before, draft.after].entries()) {
    await periods.nth(index).getByTestId('report-body-source')
      .getByText(`${source.source_id} · 第 ${source.revision} 版`, { exact: true }).waitFor();
  }
  assert.equal(await preview.getByRole('button').count(), 0);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  return preview;
}

async function checkReportComparison(preview, after) {
  assert.deepEqual(await preview.getByRole('heading', { level: 3 }).allTextContents(), [
    '報告文', '保存時の前後の比較', '未確定事項', '次の確認事項',
  ]);
  assert.deepEqual(await preview.getByTestId('report-body-metric').evaluateAll(items => items.map(item => item.dataset.cell)), cells);
  for (const [index, observation] of [beforeReport, reportFixture(after)].entries()) {
    const period = preview.getByTestId('report-body-period').nth(index);
    const { start_at, end_at, time_zone } = observation.period;
    assert.equal(await period.getByTestId('report-body-range').textContent(),
      `${start_at} 以上 ～ ${end_at} 未満 · UTC${time_zone}`);
    for (const [metric, label, definition] of [
      ['events', 'イベント', observation.event_definition],
      ['receptions', '実受付', observation.reception_definition],
    ]) {
      const row = period.locator(`[data-cell$=".${metric}"]`);
      const count = observation[metric];
      assert.equal(await row.locator('dt').textContent(), label);
      assert.equal(await row.locator('strong').textContent(), count.state === 'measured' ? count.value + ' 件' : '未取得');
      assert.equal(await row.locator('p').textContent(), definition);
    }
    const source = period.getByTestId('report-body-source');
    await source.getByText(observation.subject_id, { exact: true }).waitFor();
    await source.getByText('架空の受付集計', { exact: true }).waitFor();
    assert.match(await source.locator('dd').nth(2).textContent(), /^\d{4}-\d{2}-\d{2}T/);
  }
  const assessment = preview.getByTestId('report-body-assessment');
  await assessment.getByRole('heading', { name: '保存時の比較判定', exact: true }).waitFor();
  const [events, receptions, summary] = reportAssessments[after];
  assert.deepEqual(await assessment.locator('dt').allTextContents(), ['イベント', '実受付']);
  assert.deepEqual(await assessment.locator('dd').allTextContents(), [events, receptions]);
  assert.equal(await assessment.locator('p').textContent(), summary);
}

async function checkReportBody(page, scope, artifact, revision, draft, after) {
  const preview = await openReportBody(page, scope, artifact, revision, draft);
  if (after) await checkReportComparison(preview, after);
  await page.getByTestId('report-body-toggle').click();
  await page.getByTestId('report-body-content').waitFor({ state: 'detached' });
}

async function changeNextWorkRead(page, origin, change) {
  await page.route(origin + '/api/work', async route => {
    const response = await route.fetch({ maxRedirects: 0 });
    try {
      const payload = await response.json();
      change(payload.result);
      await route.fulfill({ response, json: payload });
    } finally {
      await response.dispose();
    }
  }, { times: 1 });
}

async function rejectMismatchedBody(page, origin) {
  const metricMismatches = [
    draft => {
      for (const observation of draft.cited_content) observation.event_definition += '（別の定義）';
    },
    draft => {
      const shifted = [['02', '09'], ['09', '16']];
      for (const [index, [start, end]] of shifted.entries()) {
        const period = draft.cited_content[index].period;
        period.start_at = '2026-12-' + start + period.start_at.slice(10);
        period.end_at = '2026-12-' + end + period.end_at.slice(10);
        draft.cited_sources[index].period = period;
      }
    },
    draft => { draft.cited_content[1].events.value = '11'; },
    draft => {
      draft.cited_content[1].receptions = { state: 'not_acquired' };
      draft.comparison.receptions = 'unknown';
      draft.comparison.assessment = 'pending';
    },
  ];
  const cases = [
    ...reportSections.map(([field]) => work => { work.drafts[0].draft[field] += '（食い違い）'; }),
    work => { work.scope.work_id = '00000000-0000-4000-8000-000000000999'; },
    work => { work.drafts[0].artifact_id = '00000000-0000-4000-8000-000000000997'; },
    work => { work.drafts[0].revision += 1; },
    work => {
      const sourceId = '00000000-0000-4000-8000-000000000998';
      work.drafts[0].draft.after.source_id = sourceId;
      work.drafts[0].cited_sources[1].source.source_id = sourceId;
    },
    work => {
      work.drafts[0].draft.after.revision += 1;
      work.drafts[0].cited_sources[1].source.revision += 1;
    },
    // 各判定の1項目だけを変え、本文・明細・出典・現在資料を保つ。
    ...['events', 'receptions', 'assessment'].map(field => work => {
      work.drafts[0].comparison[field] = 'unchanged';
    }),
    ...metricMismatches.map(change => work => {
      const [draft] = work.drafts;
      change(draft);
      // 再読応答内で同じ出典版の内容をそろえ、画面に読込済みの明細との違いを検査する。
      work.sources = draft.cited_sources.map((evidence, index) => ({ evidence, content: draft.cited_content[index] }));
      work.comparison = draft.comparison;
    }),
  ];
  for (const change of cases) {
    await changeNextWorkRead(page, origin, change);
    await page.getByTestId('report-body-toggle').click();
    const stopped = page.getByTestId('export-stopped');
    await stopped.waitFor();
    assert.match(await stopped.textContent(), /報告文のプレビューを中止/);
    await page.getByTestId('report-body-toggle').waitFor();
    assert.equal(await page.getByTestId('report-body-content').count(), 0);
  }
}

async function checkAlternateAssessments(page, { origin, artifact }, scope) {
  // 既存の狭幅試験で、計測経路の点検と両方不変の保存版も架空の読取応答で開く。
  async function refresh() {
    const read = page.waitForResponse(response => reportRead(response.request()));
    await page.locator('#refresh').click();
    await read;
    await saved(page, artifact, 1).waitFor();
  }

  for (const [fixture, events, assessment] of [
    ['steady_receptions', 'decreased', 'check_measurement'],
    ['unchanged', 'unchanged', 'unchanged'],
  ]) {
    const change = work => {
      const [draft] = work.drafts;
      const content = reportFixture(fixture);
      draft.cited_content[1] = content;
      work.sources[1].content = content;
      draft.comparison = work.comparison = { events, receptions: 'unchanged', assessment };
    };
    await changeNextWorkRead(page, origin, change);
    await refresh();
    await changeNextWorkRead(page, origin, change);
    await checkReportBody(page, scope, artifact, 1, reportDraft, fixture);
  }
  await refresh();
}

async function openReportChanges(page, revision) {
  const details = page.getByTestId('report-changes');
  const summary = details.locator('summary');
  assert.equal(await summary.textContent(), `第 1 版と最新版（第 ${revision} 版）の変更点`);
  assert.equal(await details.evaluate(element => element.open), false);
  await summary.press('Enter');
  assert.equal(await details.evaluate(element => element.open), true);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  assert.equal(await details.locator('button, input, textarea, a').count(), 0);
  const sections = await details.locator('section').evaluateAll(items => items.map(item => ({
    label: item.querySelector('h3').textContent,
    versions: Array.from(item.querySelectorAll('dt'), element => element.textContent),
    values: Array.from(item.querySelectorAll('dd'), element => element.textContent),
  })));
  for (const section of sections) {
    assert.deepEqual(section.versions, ['選択版 · 第 1 版', `最新版 · 第 ${revision} 版`]);
  }
  return Object.fromEntries(sections.map(({ label, values }) => [label, values]));
}

async function checkSavedChanges(page, measured) {
  const diff = await openReportChanges(page, 2);
  assert.deepEqual(diff['報告文'], [reportDraft.body, '比較ファイルに含めない架空の改訂本文']);
  assert.deepEqual(diff['後期 · 実受付の件数'], measured ? ['4 件', '5 件'] : ['0 件', '未取得']);
  assert.deepEqual(diff['後期 · 出典IDと版'], [1, 2].map(n => `${reportDraft.after.source_id} · 第 ${n} 版`));
  assert.equal(diff['未確定事項'], undefined);
  assert.equal(diff['次の確認事項'], undefined);
  assert.equal(diff['イベントの変化'], undefined);
  assert.deepEqual(diff['実受付の変化'], measured ? undefined : ['減少', '不明']);
  assert.deepEqual(diff['比較判定'], measured ? undefined : [bothDecreased[2], reportAssessments.unavailable[2]]);
  assert.doesNotMatch(await page.getByTestId('report-changes').textContent(), /編集中|第2版に残した|別の架空の報告/);
}

async function checkSimulatedChanges(page, { origin, artifact }, scope) {
  // 読取応答だけに第1版から作った最新版を追加。現在資料の値はそのまま残す。
  const longText = '追加確認\n' + 'a'.repeat(750);
  const subject = '00000000-0000-4000-8000-000000000995';
  for (const revision of [3, 4, 5]) {
    const addRevision = work => {
      const next = structuredClone(work.drafts.find(item => item.artifact_id === artifact && item.revision === 1));
      next.revision = revision;
      work.drafts.unshift(next);
      if (revision === 3) return;
      next.draft.before.revision = next.cited_sources[0].source.revision = 2;
      if (revision === 4) return;
      next.draft.after.revision = next.cited_sources[1].source.revision = 3;
      next.draft.uncertainties = longText;
      next.draft.next_steps = '架空の集計期間を確認する';
      for (const [index, observation] of next.cited_content.entries()) {
        observation.subject_id = subject;
        observation.event_definition = '別のイベント定義';
        observation.reception_definition = '別の実受付定義';
        const period = observation.period;
        period.start_at = period.start_at.replace('2026-12', '2026-11');
        period.end_at = period.end_at.replace('2026-12', '2026-11');
        next.cited_sources[index].period = period;
      }
    };
    await changeNextWorkRead(page, origin, addRevision);
    await page.locator('#refresh').click();
    await saved(page, artifact, revision).waitFor();
    await changeNextWorkRead(page, origin, addRevision);
    await openReportBody(page, scope, artifact, 1, reportDraft);
    const diff = await openReportChanges(page, revision);
    if (revision === 3) {
      assert.deepEqual(diff, {});
      await page.getByTestId('report-changes').getByText('報告の文章・4明細・判定に変更はありません。').waitFor();
    } else if (revision === 4) {
      assert.deepEqual(diff, { '前期 · 出典IDと版': [1, 2].map(n => `${reportDraft.before.source_id} · 第 ${n} 版`) });
    } else {
      assert.deepEqual(diff['未確定事項'], [reportDraft.uncertainties, longText]);
      assert.deepEqual(diff['次の確認事項'], [reportDraft.next_steps, '架空の集計期間を確認する']);
      for (const [phase, original] of [['前期', beforeReport], ['後期', reportFixture('zero')]]) {
        assert.deepEqual(diff[phase + ' · 対象ID'], [original.subject_id, subject]);
        assert.deepEqual(diff[phase + ' · イベントの定義'], [original.event_definition, '別のイベント定義']);
        assert.deepEqual(diff[phase + ' · 実受付の定義'], [original.reception_definition, '別の実受付定義']);
        const { start_at, end_at } = original.period;
        assert.deepEqual(diff[phase + ' · 開始日時（以上）'], [start_at, start_at.replace('2026-12', '2026-11')]);
        assert.deepEqual(diff[phase + ' · 終了日時（未満）'], [end_at, end_at.replace('2026-12', '2026-11')]);
      }
      assert.equal(diff['比較判定'], undefined);
    }
  }
  await page.locator('#refresh').click();
  await saved(page, artifact, 5).waitFor({ state: 'detached' });
  await saved(page, artifact, 1).waitFor();
  assert.equal(await page.getByTestId('report-changes').count(), 0);
}

async function checkReturnToLatest(page, { origin, artifact, all }, scope) {
  const unrelated = '00000000-0000-4000-8000-000000000996';
  const first = saved(page, artifact, 1);
  const second = saved(page, artifact, 2);
  const latest = work => work.drafts.find(item => item.artifact_id === artifact && item.revision === 2);
  const longBody = '別の架空の報告\n' + '改行のない架空の報告文'.repeat(75);
  const addUnrelated = work => {
    const other = latest(work);
    work.drafts.unshift({
      ...other, artifact_id: unrelated, revision: 9,
      draft: { ...other.draft, body: longBody },
    });
  };
  const toggle = page.getByTestId('report-body-toggle');
  const preview = page.getByTestId('report-body-content');
  const revise = page.getByRole('button', { name: '最新版を開いて編集', exact: true });
  const refreshGuide = page.getByText('この報告の最新版を確認できませんでした。上部の「最新を読み込む」を押してください。', { exact: true });

  // 最新版だけが増えた、消えた、同じ版番号で差し替わった場合。旧版は引き続き確認できる。
  for (const change of [
    work => { work.drafts.unshift({ ...latest(work), revision: 3 }); },
    work => {
      const missing = latest(work);
      work.drafts = work.drafts.filter(item => item !== missing);
    },
    ...reportSections.map(([field]) => work => { latest(work).draft[field] += '（差し替え）'; }),
    work => {
      latest(work).cited_content[1].events.value = '11';
      work.sources[1].content.events.value = '11';
    },
    work => { latest(work).comparison.events = 'unchanged'; },
  ]) {
    await changeNextWorkRead(page, origin, change);
    await openReportBody(page, scope, artifact, 1, reportDraft);
    await refreshGuide.waitFor();
    assert.equal(await revise.count(), 0);
    assert.equal(await page.getByTestId('report-changes').count(), 0);
    assert.equal(await first.getAttribute('aria-pressed'), 'true');
    await toggle.click();
    await preview.waitFor({ state: 'detached' });
  }

  // 版番号の大きい別報告が先頭にあっても、移動先は同じ報告の第2版。
  await changeNextWorkRead(page, origin, addUnrelated);
  await page.locator('#refresh').click();
  await saved(page, unrelated, 9).click();
  await changeNextWorkRead(page, origin, addUnrelated);
  await toggle.focus();
  await toggle.press('Enter');
  await preview.getByTestId('report-body-body').waitFor();
  assert.equal(await preview.getByTestId('report-body-body').textContent(), longBody);
  assert.ok(await preview.evaluate(panel => panel.scrollWidth <= panel.clientWidth));
  assert.equal(await toggle.evaluate(button => document.activeElement === button), true);
  await toggle.press('Space');
  await preview.waitFor({ state: 'detached' });
  await second.click();
  await page.locator('#body').fill('第2版に残した架空の入力');
  await first.click();
  assert.equal(await page.locator('#body').evaluate(field => field.readOnly), true);
  assert.equal(await page.locator('#local-body').inputValue(), '編集中の架空の報告文');
  await changeNextWorkRead(page, origin, addUnrelated);
  await openReportBody(page, scope, artifact, 1, reportDraft);
  await page.getByText('確認時の最新版は第 2 版です。', { exact: true }).waitFor();
  assert.equal(await refreshGuide.count(), 0);

  let requests = 0;
  const observe = request => { if (request.method() === 'POST') requests += 1; };
  page.on('request', observe);
  try {
    await checkSavedChanges(page, !!all);
    await page.getByTestId('report-changes').locator('summary').press('Space');
    assert.equal(await page.getByTestId('report-changes').evaluate(element => element.open), false);
    await revise.click();
    await preview.waitFor({ state: 'detached' });
    assert.equal(await second.getAttribute('aria-pressed'), 'true');
    assert.equal(await saved(page, unrelated, 9).getAttribute('aria-pressed'), 'false');
    assert.equal(await page.locator('#editor').evaluate(editor => document.activeElement === editor), true);
    assert.equal(await page.locator('#body').evaluate(field => field.readOnly), false);
    assert.equal(await page.locator('#body').inputValue(), '第2版に残した架空の入力');
    assert.equal(requests, 0);
  } finally {
    page.off('request', observe);
  }

  await toggle.click();
  await preview.waitFor();
  assert.equal(await revise.count(), 0);
  assert.equal(await page.getByTestId('report-changes').count(), 0);
  assert.equal(await refreshGuide.count(), 0);
  await first.click();
  assert.equal(await page.locator('#body').inputValue(), reportDraft.body);
  assert.equal(await page.locator('#local-body').inputValue(), '編集中の架空の報告文');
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

async function exportFiles(page, root, expected) {
  const csv = await download(page, root.getByTestId('report-csv'), 'strait-report.csv');
  assert.ok(csv.equals(Buffer.from(expected.csv, 'utf8')), 'CSVの明細が専用MCPの引用と一致しません');
  const png = await download(page, root.getByTestId('report-png'), 'strait-report.png');
  return comparePng(root.getByTestId('report-preview-content').locator('canvas'), png);
}

// 本物の読取結果の引渡し、または画像変換のコールバックだけを遅らせる。
async function delayResult(page, mode, finish = 'finishExport') {
  await page.evaluate(({ mode, finish }) => {
    if (mode === 'read') {
      const original = Response.prototype.json;
      Response.prototype.json = async function () {
        const value = await original.call(this);
        if (new URL(this.url).pathname === '/api/work') {
          Response.prototype.json = original;
          await new Promise(resolve => { window[finish] = resolve; });
        }
        return value;
      };
    } else {
      const original = HTMLCanvasElement.prototype.toBlob;
      HTMLCanvasElement.prototype.toBlob = function (callback, ...args) {
        HTMLCanvasElement.prototype.toBlob = original;
        original.call(this, blob => { window[finish] = () => callback(blob); }, ...args);
      };
    }
  }, { mode, finish });
}

async function holdReportBody(page) {
  await delayResult(page, 'read', 'finishReportBody');
  const read = page.waitForResponse(response => reportRead(response.request()));
  await page.getByTestId('report-body-toggle').click();
  const response = await read;
  assert.equal((await response.json()).status, 'ok');
  await page.waitForFunction(() => typeof window.finishReportBody === 'function');
  assert.equal(await page.getByTestId('report-body-content').count(), 0);
}

async function releaseReportBody(page, finish = 'finishReportBody') {
  await page.evaluate(async finish => {
    window[finish]();
    delete window[finish];
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  }, finish);
  assert.equal(await page.getByTestId('report-body-content').count(), 0);
}

async function refreshSameReport(page, scope, artifact, revision) {
  const refresh = page.locator('#refresh');
  await delayResult(page, 'read', 'finishReportRefresh');
  const read = page.waitForResponse(response => reportRead(response.request()));
  await refresh.click();
  const response = await read;
  assert.deepEqual(response.request().postDataJSON().scope, scope);
  assert.equal((await response.json()).status, 'ok');
  await page.waitForFunction(() => typeof window.finishReportRefresh === 'function');
  assert.equal(await page.getByTestId('report-body-content').count(), 0);
  await releaseReportBody(page, 'finishReportRefresh');
  await page.locator('#refresh:enabled').waitFor();
  assert.equal(await saved(page, artifact, revision).getAttribute('aria-pressed'), 'true');
  assert.equal(await page.getByTestId('report-body-content').count(), 0);
}

async function rejectReopenedBody(page, origin, scope, handleRequest) {
  const send = Promise.withResolvers();
  // 要求の送信を待たせ、DBで撤回されたあとの実際の拒否を受け取る。
  await page.route(origin + '/api/work', async route => {
    await send.promise;
    // 単発の経路が解除される前に、通常と同じ通信制限でこの要求を処理し終える。
    await handleRequest(route);
  }, { times: 1 });
  const read = page.waitForResponse(response => reportRead(response.request()));
  const content = page.getByTestId('report-body-content');
  try {
    await page.getByTestId('report-body-toggle').click();
    await page.getByText('閲覧許可と保存版を確認しています…', { exact: true }).waitFor();
    assert.equal(await content.count(), 0);
  } finally {
    send.resolve();
  }
  const response = await read;
  assert.deepEqual(response.request().postDataJSON().scope, scope);
  assert.equal((await response.json()).code, 'denied');
  await page.getByRole('heading', { name: 'この仕事を開けません' }).waitFor();
  assert.equal(await content.count(), 0);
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
  const unexpectedRequests = [];
  const errors = [];
  let downloads = 0;
  async function createPage() {
    const page = await context.newPage();
    if (!initial.all) await page.setViewportSize({ width: 375, height: 812 });
    page.setDefaultTimeout(7500);
    page.on('download', () => { downloads += 1; });
    page.on('pageerror', error => errors.push(error.name));
    return page;
  }
  const page = await createPage();
  function handleRequest(route) {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === initial.origin && (request.method() === 'GET'
      || reportRead(request) || contextRead(request))) return route.continue();
    unexpectedRequests.push(request.method());
    return route.abort();
  }
  await context.route('**/*', handleRequest);
  const opened = page.waitForResponse(response => reportRead(response.request()));
  await openWork(page, initial);
  await saved(page, initial.artifact, 1).waitFor();
  const { scope } = (await opened).request().postDataJSON();
  assert.equal(new URL(page.url()).hash, '');
  assert.equal(await page.getByTestId('saved-draft').count(), 1);
  const root = page.getByTestId('report-export');
  await page.getByTestId('new-draft').click();
  assert.equal(await root.count(), 0);
  assert.equal(await page.getByTestId('report-body-toggle').count(), 0);
  await saved(page, initial.artifact, 1).click();
  for (const [field, heading] of reportSections) await page.locator('#' + field).fill('編集中の架空の' + heading);
  if (initial.all) await rejectMismatchedBody(page, initial.origin);
  await checkReportBody(page, scope, initial.artifact, 1, reportDraft);
  for (const [field, heading] of reportSections) {
    assert.equal(await page.locator('#' + field).inputValue(), '編集中の架空の' + heading);
  }
  if (!initial.all) await checkAlternateAssessments(page, initial, scope);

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
  await checkReportBody(page, scope, initial.artifact, 1, reportDraft, initial.all ? 'after' : 'zero');
  await checkSelection(root, selected);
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
  await checkReportBody(page, scope, initial.artifact, 2, {
    ...reportDraft, body: '比較ファイルに含めない架空の改訂本文', after: { ...reportDraft.after, revision: 2 },
  }, initial.all ? 'corrected' : 'unavailable');
  const revisedImage = await exportFiles(page, root, corrected.revised);
  assert.notEqual(initialImage.fingerprint, revisedImage.fingerprint);
  await interruptExport(page, root, initial.artifact, 'read');
  await saved(page, initial.artifact, 2).click();
  await interruptExport(page, root, initial.artifact, 'png');
  // 同じ版に戻っても切替前の読取を再利用しない。
  await holdReportBody(page);
  await saved(page, initial.artifact, 2).click();
  await saved(page, initial.artifact, 1).click();
  await releaseReportBody(page);

  // 表示済みと読取途中の両方から、同じ保存版を手動で読み直す。
  await openReportBody(page, scope, initial.artifact, 1, reportDraft);
  await checkSavedChanges(page, !!initial.all);
  await refreshSameReport(page, scope, initial.artifact, 1);
  await holdReportBody(page);
  await refreshSameReport(page, scope, initial.artifact, 1);
  await releaseReportBody(page);
  await checkReportBody(page, scope, initial.artifact, 1, reportDraft, initial.all ? 'after' : 'zero');

  await checkReturnToLatest(page, initial, scope);
  if (!initial.all) await checkSimulatedChanges(page, initial, scope);
  await saved(page, initial.artifact, 2).click();
  await selectVersion(page, root, initial.artifact, 1, corrected.original);
  await exportFiles(page, root, corrected.original);
  // 別の画面を正常に開いて閉じ、既存の保存操作による拒否と独立に試す。
  const reopen = await createPage();
  await openWork(reopen, initial);
  await saved(reopen, initial.artifact, 1).click();
  await checkReportBody(reopen, scope, initial.artifact, 1, reportDraft);
  await page.bringToFront();
  await holdReportBody(page);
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
  await releaseReportBody(page);
  for (const id of ['report-export', 'report-preview-content', 'report-csv', 'report-png',
    'report-body-preview', 'saved-draft', 'comparison-table']) {
    assert.equal(await page.getByTestId(id).count(), 0);
  }
  assert.equal(await page.locator('canvas, #body').count(), 0);
  await rejectReopenedBody(reopen, initial.origin, scope, handleRequest);
  await context.close();
  assert.equal(before, initial.all ? 9 : 7);
  assert.equal(downloads, before);
  assert.deepEqual(unexpectedRequests, []);
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
  process.stdin.destroy();
}

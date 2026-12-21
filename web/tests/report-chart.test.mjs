import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { parseSheet } from '../src/read-sheet.ts';
import { drawReportChart } from '../src/report-chart.ts';
import { reportCells, selectReportRows } from '../src/report-rows.ts';

const scope = {
  purpose: 'client_operations',
  business_id: '00000000-0000-4000-8000-000000000401',
  work_id: '00000000-0000-4000-8000-000000000402',
};
const version = { artifact_id: '00000000-0000-4000-8000-000000000403', revision: 5 };
const acquiredAt = '2026-12-16T09:31:28+09:00';
const comparison = { events: 'decreased', receptions: 'decreased', assessment: 'both_decreased_cause_unknown' };

function fixture(name) {
  const path = '../../crates/strait-contract/tests/fixtures/report/' + name + '.json';
  return JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));
}

function select(cells, afterName = 'after', change = () => {}) {
  const draft = fixture('draft');
  draft.after.revision = 3;
  const content = [fixture('before'), fixture(afterName)];
  change(content);
  const evidence = content.map((item, index) => ({
    source: [draft.before, draft.after][index],
    locator: '表示外の所在',
    acquired_at: acquiredAt,
    published_at: null,
    period: item.period,
    usage_terms: '表示外の利用条件',
  }));
  const work = parseSheet(scope, {
    objective: '表示外の仕事',
    sources: evidence.map((item, index) => ({
      evidence: { ...item, source: { ...item.source, revision: 4 } },
      content: { ...content[index], reception_definition: '表示外の最新指標定義' },
    })),
    comparison,
    drafts: [{ ...version, draft, cited_sources: evidence, cited_content: content, comparison }],
  });
  assert.ok(work);
  const result = selectReportRows(work, { scope, version, cells });
  assert.ok(result);
  return result;
}

function recordingCanvas({ characterWidth = 0.56, axisDigitWidth } = {}) {
  const segmenter = new Intl.Segmenter('ja', { granularity: 'grapheme' });
  const draws = [];
  const transforms = [];
  const context = {
    measureText(value) {
      const size = Number(/ (\d+)px/.exec(this.font)[1]);
      const width = axisDigitWidth && size === 16 && /^\d+$/.test(value)
        ? value.length * axisDigitWidth
        : Array.from(segmenter.segment(value), ({ segment }) =>
        size * (/[^\x00-\x7f]/u.test(segment) ? 1 : characterWidth),
        ).reduce((sum, width) => sum + width, 0);
      return {
        width,
        actualBoundingBoxLeft: 0,
        actualBoundingBoxRight: width,
        actualBoundingBoxAscent: value ? size * 0.78 : 0,
        actualBoundingBoxDescent: value ? size * 0.2 : 0,
      };
    },
    setTransform(...args) {
      transforms.push(args);
    },
    fillRect(x, y, width, height) {
      draws.push({ kind: 'rect', color: this.fillStyle, x, y, width, height });
    },
    fillText(value, x, y) {
      const metric = this.measureText(value);
      draws.push({ kind: 'text', value, x, y, width: metric.width,
        top: y - metric.actualBoundingBoxAscent, bottom: y + metric.actualBoundingBoxDescent });
    },
  };
  const canvas = { width: 300, height: 150, getContext: kind => kind === '2d' ? context : null };
  return { canvas, draws, transforms };
}

function drawnText(recording) {
  return recording.draws.filter(draw => draw.kind === 'text').map(draw => draw.value).join('\n');
}

function bars(recording) {
  return recording.draws.filter(draw => draw.kind === 'rect' && draw.height === 13
    && ['#2354a0', '#1765d8'].includes(draw.color));
}

function assertTextFits(recording) {
  const text = recording.draws.filter(draw => draw.kind === 'text');
  for (const [index, line] of text.entries()) {
    assert.ok(line.x >= 0 && line.top >= 0 && line.x + line.width <= recording.canvas.width / 2
      && line.bottom <= recording.canvas.height / 2, line.value);
    for (const other of text.slice(index + 1)) {
      const overlap = line.x < other.x + other.width && other.x < line.x + line.width
        && line.top < other.bottom && other.top < line.bottom;
      assert.ok(!overlap, `${line.value} / ${other.value}`);
    }
  }
}

test('選択した保存報告の値と根拠だけを2倍の解像度で描く', () => {
  const recording = recordingCanvas();
  const detail = select(['after.receptions', 'before.events']);
  assert.equal(drawReportChart(recording.canvas, detail), true);
  assert.deepEqual(recording.transforms, [[2, 0, 0, 2, 0, 0]]);
  assert.equal(recording.canvas.width, 2080);
  assert.ok(recording.canvas.height <= 3280);

  const shown = drawnText(recording);
  for (const label of [
    '顧客報告の比較', '社内用', '4件中 2件を選択', '報告ID ' + version.artifact_id + ' ／ 版 5',
    '前期 ／ イベント', '後期 ／ 実受付', '20 件', '4 件', '指標定義（単位 件）',
    '受付台帳に登録した問い合わせ件数', '開始（以上） 2026-12-08T00:00:00+09:00',
    '終了（未満） 2026-12-15T00:00:00+09:00', '時差 UTC+09:00', '取得日時 ' + acquiredAt,
    '出典ID 00000000-0000-4000-8000-000000000303 ／ 版 3',
  ]) assert.ok(shown.includes(label), label);
  assert.doesNotMatch(shown, /前期 ／ 実受付|後期 ／ イベント|表示外|不明|原因|イベントの記録方法/);
  assertTextFits(recording);

  const [before, after] = bars(recording);
  assert.equal(before.x, after.x);
  assert.ok(before.y < after.y);
  assert.equal(before.width, 432);
  assert.equal(after.width / before.width, 0.2);
});

test('十進整数の最大値をそのまま示し、異なる指標でも一つの軸を使う', () => {
  const maximum = '18446744073709551615';
  const almostHalf = '9223372036854775807';
  const detail = select(reportCells, 'after', ([before, after]) => {
    before.events.value = maximum;
    after.receptions.value = almostHalf;
  });
  const recording = recordingCanvas({ characterWidth: 0.62 });
  assert.equal(drawReportChart(recording.canvas, detail), true);
  const shown = drawnText(recording);
  assert.ok(shown.includes('\n' + maximum + '\n'));
  assert.ok(shown.includes(maximum + ' 件'));
  assert.ok(shown.includes(almostHalf + ' 件'));
  const [largest, , , half] = bars(recording);
  assert.equal(half.x, largest.x);
  assert.equal(half.width, largest.width / 2);
  assertTextFits(recording);
});

test('0件、未取得、正の件数を区別し、未取得だけなら共通軸を出さない', () => {
  const detail = select(['before.events', 'before.receptions', 'after.receptions'], 'unavailable', ([before]) => {
    before.receptions.value = '0';
  });
  const mixed = recordingCanvas();
  assert.equal(drawReportChart(mixed.canvas, detail), true);
  assert.match(drawnText(mixed), /20 件[\s\S]*0 件[\s\S]*未取得/);
  assert.deepEqual(bars(mixed).map(draw => draw.width), [432]);

  const zero = recordingCanvas();
  assert.equal(drawReportChart(zero.canvas, select(['after.receptions'], 'zero')), true);
  assert.match(drawnText(zero), /共通軸（件）[\s\S]*0 件/);
  assert.doesNotMatch(drawnText(zero), /未取得|実測値なし/);
  assert.equal(bars(zero).length, 0);

  const missing = recordingCanvas();
  assert.equal(drawReportChart(missing.canvas, select(['after.receptions'], 'unavailable')), true);
  assert.match(drawnText(missing), /実測値なし[\s\S]*未取得/);
  assert.doesNotMatch(drawnText(missing), /0 件|共通軸（件）/);
  assert.equal(bars(missing).length, 0);
});

test('長い定義と取得日時を欠落・文字の重なりなしに複数行へ置く', () => {
  const longDefinition = '架空の受付集計の定義'.repeat(8) + 'か\u3099。';
  const nextLine = '同じ受付の重複は集計対象から除く。';
  const recording = recordingCanvas();
  const detail = select(['before.receptions'], 'after', ([before, after]) => {
    before.reception_definition = after.reception_definition = longDefinition + '\r\n' + nextLine;
  });
  assert.equal(drawReportChart(recording.canvas, detail), true);
  const text = recording.draws.filter(draw => draw.kind === 'text').map(draw => draw.value);
  const labels = text.slice(text.indexOf('指標定義（単位 件）') + 1, text.indexOf(nextLine));
  assert.ok(labels.length > 1);
  assert.equal(labels.join(''), longDefinition);
  assert.ok(labels.every(value => !value.startsWith('\u3099')));
  assert.ok(text.includes('取得日時 ' + acquiredAt));
  assertTextFits(recording);
});

test('行数、全高、字幅の上限を超える場合は描画もCanvasの拡張もしない', () => {
  const tooManyLines = select(['before.events'], 'after', ([before, after]) => {
    before.event_definition = after.event_definition = Array(9).fill('架空の定義').join('\n');
  });
  const tooTall = select(reportCells, 'after', content => {
    const definition = Array(8).fill('架空の定義').join('\n');
    for (const entry of content) entry.event_definition = entry.reception_definition = definition;
  });
  const wide = select(['before.events']);

  for (const [detail, options] of [[tooManyLines], [tooTall], [wide, { characterWidth: 4 }]]) {
    const recording = recordingCanvas(options);
    assert.equal(drawReportChart(recording.canvas, detail), false);
    assert.deepEqual(recording.draws, []);
    assert.equal(recording.canvas.width, 300);
    assert.equal(recording.canvas.height, 150);
  }
});

test('2Dの描画先がなければ失敗を返す', () => {
  assert.equal(drawReportChart({ getContext: () => null }, select(['before.events'])), false);
});

test('共通軸の両端はラベル間の余白を含めて同じ幅に収める', () => {
  const detail = select(['before.events'], 'after', ([before]) => {
    before.events.value = '18446744073709551615';
  });
  const justFits = recordingCanvas({ axisDigitWidth: 20 });
  assert.equal(drawReportChart(justFits.canvas, detail), true);
  assertTextFits(justFits);

  const tooWideTogether = recordingCanvas({ axisDigitWidth: 21 });
  assert.equal(drawReportChart(tooWideTogether.canvas, detail), false);
  assert.deepEqual(tooWideTogether.draws, []);
});

import type { ReportRows } from './report-rows.ts';

const width = 1040;
const maxHeight = 1640;
const scale = 2;
const margin = 48;
const chartWidth = 432;
const detailX = 528;
const detailWidth = width - detailX - margin;

const colors = {
  paper: '#ffffff',
  navy: '#122849',
  ink: '#183559',
  muted: '#4c6582',
  light: '#c3d9f7',
  rule: '#d8e4f3',
  track: '#edf3fb',
  before: '#2354a0',
  after: '#1765d8',
};

const family = '"Yu Gothic UI", Meiryo, "Hiragino Sans", "Noto Sans CJK JP", system-ui, sans-serif';
const digits = '"Cascadia Mono", Consolas, "SFMono-Regular", "Yu Gothic UI", Meiryo, monospace';

type TextStyle = Readonly<{ font: string; lineHeight: number; baseline: number; color: string }>;
const hero = { font: '700 38px ' + family, lineHeight: 54, baseline: 42, color: colors.paper };
const heroInfo = { font: '500 17px ' + family, lineHeight: 26, baseline: 19, color: colors.light };
const badge = { font: '700 16px ' + family, lineHeight: 26, baseline: 19, color: colors.paper };
const label = { font: '700 18px ' + family, lineHeight: 28, baseline: 21, color: colors.ink };
const valueStyle = { font: '700 28px ' + digits, lineHeight: 40, baseline: 31, color: colors.navy };
const missingStyle = { ...label, color: colors.muted };
const detailStyle = { font: '500 16px ' + family, lineHeight: 25, baseline: 18, color: colors.muted };

const phaseLabel = { before: '前期', after: '後期' };
const metricLabel = { events: 'イベント', receptions: '実受付' };

type TextLine = { value: string; x: number; y: number; style: TextStyle };
type Rectangle = { x: number; y: number; w: number; h: number; color: string };

function setTextDefaults(ctx: CanvasRenderingContext2D) {
  ctx.textAlign = 'left';
  ctx.textBaseline = 'alphabetic';
  ctx.direction = 'ltr';
}

function textWidth(metrics: TextMetrics) {
  return Math.max(0, metrics.actualBoundingBoxLeft) + Math.max(metrics.width, metrics.actualBoundingBoxRight);
}

// Canvasの描画命令を出す前に、全行のサイズを測る。
function layout(ctx: CanvasRenderingContext2D, detail: ReportRows) {
  const lines: TextLine[] = [];
  const rectangles: Rectangle[] = [];
  const segmenter = new Intl.Segmenter('ja', { granularity: 'grapheme' });
  let fits = true;
  function rect(x: number, y: number, w: number, h: number, color: string) {
    rectangles.push({ x, y, w, h, color });
  }
  function text(
    value: string, x: number, y: number, available: number, style: TextStyle, maxLines = 1, right = false,
  ) {
    if (!fits) return y;
    if (value.length > 4096) {
      fits = false;
      return y;
    }
    ctx.font = style.font;
    let used = 0;
    function place(line: string) {
      const metrics = ctx.measureText(line);
      const span = textWidth(metrics);
      if (++used > maxLines || !Number.isFinite(span) || span > available
        || metrics.actualBoundingBoxAscent > style.baseline
        || metrics.actualBoundingBoxDescent > style.lineHeight - style.baseline) {
        fits = false;
        return;
      }
      const start = x + Math.max(0, metrics.actualBoundingBoxLeft) + (right ? available - span : 0);
      lines.push({ value: line, x: start, y: y + style.baseline, style });
      y += style.lineHeight;
    }
    for (const paragraph of value.split(/\r\n|[\r\n\u2028\u2029]/u)) {
      if (textWidth(ctx.measureText(paragraph)) <= available) {
        place(paragraph);
      } else {
        let line = '';
        for (const { segment } of segmenter.segment(paragraph)) {
          const candidate = line + segment;
          if (line && textWidth(ctx.measureText(candidate)) > available) {
            place(line);
            if (!fits) return y;
            line = segment;
          } else {
            line = candidate;
          }
        }
        place(line);
      }
      if (!fits) return y;
    }
    return y;
  }

  const maximum = detail.rows.reduce<bigint | undefined>((largest, row) => {
    if (row.state !== 'measured') return largest;
    const value = BigInt(row.value);
    return largest === undefined || value > largest ? value : largest;
  }, undefined);

  rect(0, 0, width, 150, colors.navy);
  rect(0, 0, 8, 150, colors.after);
  text('顧客報告の比較', margin, 21, 620, hero);
  rect(width - margin - 84, 28, 84, 31, colors.before);
  text('社内用', width - margin - 71, 30, 58, badge);
  text('報告ID ' + detail.version.artifact_id + ' ／ 版 ' + detail.version.revision, margin, 88, 680, heroInfo);
  text(`${detail.totalCount}件中 ${detail.selectedCount}件を選択`, 760, 88, width - margin - 760, heroInfo, 1, true);

  text(maximum === undefined ? '実測値なし' : '共通軸（件）', margin, 164, chartWidth, label);
  text('選択した明細の根拠', detailX, 164, detailWidth, label);
  if (maximum !== undefined) {
    ctx.font = detailStyle.font;
    const zeroWidth = Math.ceil(textWidth(ctx.measureText('0')));
    text('0', margin, 194, Math.min(zeroWidth, chartWidth), detailStyle);
    if (maximum > 0n) {
      const start = zeroWidth + 8;
      text(maximum.toString(), margin + start, 194, chartWidth - start, detailStyle, 1, true);
    }
    rect(margin, 221, chartWidth, 1, colors.rule);
    rect(margin, 217, 1, 5, colors.muted);
    if (maximum > 0n) rect(margin + chartWidth - 1, 217, 1, 5, colors.muted);
  }

  let y = 232;
  for (const row of detail.rows) {
    const top = y + 16;
    const rowColor = colors[row.phase];
    rect(margin, top + 5, 4, 21, rowColor);
    text(phaseLabel[row.phase] + ' ／ ' + metricLabel[row.metric], margin + 15, top, chartWidth - 15, label);
    if (row.state === 'measured') {
      text(row.value + ' ' + row.unit, margin, top + 36, chartWidth, valueStyle);
      rect(margin, top + 91, maximum === 0n ? 1 : chartWidth, 13, colors.track);
      if (maximum && row.value !== '0') {
        const length = chartWidth * (Number(row.value) / Number(maximum));
        rect(margin, top + 91, length, 13, rowColor);
      }
      if (row.value === '0') rect(margin, top + 89, 1, 17, rowColor);
    } else {
      text('未取得', margin, top + 42, chartWidth, missingStyle);
    }

    let next = text('指標定義（単位 ' + row.unit + '）', detailX, top, detailWidth, label);
    next = text(row.definition, detailX, next, detailWidth, detailStyle, 8) + 7;
    next = text('開始（以上） ' + row.startAt, detailX, next, detailWidth, detailStyle, 2);
    next = text('終了（未満） ' + row.endBefore, detailX, next, detailWidth, detailStyle, 2);
    next = text('時差 UTC' + row.utcOffset, detailX, next, detailWidth, detailStyle, 2) + 7;
    next = text('出典ID ' + row.sourceId + ' ／ 版 ' + row.sourceRevision, detailX, next, detailWidth, detailStyle, 2);
    next = text('取得日時 ' + row.acquiredAt, detailX, next, detailWidth, detailStyle, 2);
    y = next + 17;
    rect(margin, y, width - 2 * margin, 1, colors.rule);
  }
  const height = y + 30;
  if (!fits || height > maxHeight) return;
  return { width, height, lines, rectangles };
}

/** 呼び出し側が現在の許可で取得した明細と、新しい空のCanvasを使う。 */
export function drawReportChart(canvas: HTMLCanvasElement, detail: ReportRows): boolean {
  if (!detail.rows.length) return false;
  const ctx = canvas.getContext('2d');
  if (!ctx) return false;

  setTextDefaults(ctx);
  const plan = layout(ctx, detail);
  if (!plan) return false;

  canvas.width = plan.width * scale;
  canvas.height = plan.height * scale;
  ctx.setTransform(scale, 0, 0, scale, 0, 0);
  setTextDefaults(ctx);
  ctx.fillStyle = colors.paper;
  ctx.fillRect(0, 0, plan.width, plan.height);
  for (const { x, y, w, h, color } of plan.rectangles) {
    ctx.fillStyle = color;
    ctx.fillRect(x, y, w, h);
  }
  for (const { value, x, y, style } of plan.lines) {
    ctx.font = style.font;
    ctx.fillStyle = style.color;
    ctx.fillText(value, x, y);
  }
  return true;
}

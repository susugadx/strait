import { presentFileMetric } from './file-comparison-display.ts';
import type { FilePeriodRows } from './file-period-rows.ts';

const navy = '#112c55';
const blue = '#135cd7';
const muted = '#485f80';
const font = '"Yu Gothic UI", Meiryo, "Noto Sans CJK JP", system-ui, sans-serif';

export function drawFilePeriods(canvas: HTMLCanvasElement, selection: FilePeriodRows): boolean {
  const { comparison, periods, sourceId, sourceRevision, medium } = selection;
  canvas.width = 2000;
  canvas.height = 1300;
  const ctx = canvas.getContext('2d');
  if (!ctx) return false;
  ctx.scale(2, 2);
  ctx.direction = 'ltr';
  ctx.textAlign = 'left';
  ctx.textBaseline = 'middle';
  const fill = (x: number, y: number, width: number, height: number, color: string) => {
    ctx.fillStyle = color;
    ctx.fillRect(x, y, width, height);
  };
  let fits = true;
  const text = (value: string, x: number, y: number, width: number, size = 16, color = navy, weight = 600) => {
    ctx.fillStyle = color;
    ctx.font = weight + ' ' + size + 'px ' + font;
    const bounds = ctx.measureText(value);
    if (Math.max(0, bounds.actualBoundingBoxLeft) + Math.max(bounds.width, bounds.actualBoundingBoxRight) > width) {
      fits = false;
      return;
    }
    ctx.fillText(value, x, y);
  };

  fill(0, 0, 1000, 650, '#fff');
  fill(0, 0, 1000, 8, blue);
  text('Strait', 42, 51, 134, 30, blue, 750);
  text((medium === 'ga4' ? 'GA4' : 'Search Console') + '　期間比較', 189, 51, 510, 26, navy, 700);
  text('社内比較用  /  UTC', 781, 51, 184, 16, muted);
  fill(40, 91, 920, 58, '#eef5ff');
  const { before, after } = periods;
  text('前期　' + before.start + ' 〜 ' + before.end, 61, 120, 384, 18);
  text('後期　' + after.start + ' 〜 ' + after.end, 506, 120, 414, 18, blue);

  const height = 384 / comparison.metrics.length;
  comparison.metrics.forEach((metric, index) => {
    const { label, before, after, change, relative, widths } = presentFileMetric(metric);
    const top = 163 + index * height;
    const middle = top + height / 2;
    fill(42, top + height - 1, 916, 1, '#cfdded');
    text(label, 43, middle - 27, 292, 19, navy, 700);
    text('増減  ' + change, 43, middle + 3, 334, 15, blue);
    if (relative !== null) text('前期比  ' + relative, 43, middle + 30, 334, 15, muted);
    [before, after].forEach((value, row) => {
      const y = middle + row * 49 - 29;
      const color = row === 0 ? muted : blue;
      text(row === 0 ? '前期' : '後期', 397, y, 56, 15, color);
      text(value, 462, y, 494, 16, navy);
      if (widths) {
        fill(463, y + 15, 490, 7, '#e6eef8');
        fill(463, y + 15, widths[row] ? Math.max(1, 4.9 * widths[row]) : 0, 7, color);
      }
    });
  });
  text('出典 ID  ' + sourceId + '  /  第' + sourceRevision + '版', 43, 580, 875, 16, navy);
  text('取得  ' + selection.acquiredAt + '  ·  比較は期間総計、明細は CSV に収録', 43, 615, 913, 15, muted, 500);
  return fits;
}

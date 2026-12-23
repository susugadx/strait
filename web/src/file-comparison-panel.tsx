import { useId, useState } from 'react';
import type { FileReportResult } from './file-report.ts';
import { compareFileDetails, orderedDetails, type DetailChange, type DetailOrder,
  compareFileReport, formatComparisonPercent, initialComparisonPeriods, type ComparisonIssue,
  type ComparisonMetric, type ComparisonPeriods, type Fraction, type PeriodCount, type PeriodRate } from './file-comparison.ts';
import './file-comparison.css';

interface Props {
  result: FileReportResult;
  onDay: (day: string) => void;
}

const periods = { before: '前期', after: '後期' };
const metricNames = { clicks: 'クリック数', impressions: '検索の表示回数', views: 'ページ閲覧数', ctr: 'クリック率（CTR）' };
const issues: Record<ComparisonIssue, string> = {
  'too-short': '比較には観測期間が2日以上必要です。',
  'invalid-day': '観測期間内で、前期と後期の開始日・終了日をすべて指定してください。',
  reversed: '各期間の開始日は終了日以前にしてください。',
  overlap: '前期の終了日より後に後期を始めてください。',
  'different-length': '前期と後期を同じ日数にしてください。',
};
const countReasons: Record<Extract<PeriodCount, { kind: 'pending' }>['reasons'][number], string> = {
  'no-day': '日付の行なし',
  'no-metric': '総計行なし',
  missing: '欠測',
  provisional: '暫定',
};
const rateReasons: Record<Extract<PeriodRate, { kind: 'pending' }>['reason'], string> = {
  incomplete: 'クリック数と表示回数の確定値が不足',
  'zero-impressions': '期間の表示回数が0',
  'clicks-without-impressions': '表示0でクリックのある日を含む',
};
const numbers = new Intl.NumberFormat('ja-JP');

export function FileComparison({ result, onDay }: Props) {
  const { medium, source_id, revision } = result.report;
  const defaults = initialComparisonPeriods(result);
  return <details className="file-comparison" data-testid="file-comparison" key={medium + ':' + source_id + ':' + revision}>
    <summary data-testid="file-comparison-toggle">期間を比較</summary>
    {defaults === null ? <p>{issues['too-short']}</p>
      : <ComparisonBody result={result} initial={defaults} onDay={onDay} />}
  </details>;
}

type Side = keyof ComparisonPeriods;

function ComparisonBody({ result, initial, onDay }: Props & { initial: ComparisonPeriods }) {
  const errorId = useId();
  const [selected, setSelected] = useState(initial);
  const outcome = compareFileReport(result, selected);
  const invalid = outcome.kind === 'invalid';
  const { period_start: min, period_end: max } = result.report;

  function choose(side: Side, edge: 'start' | 'end', day: string) {
    setSelected(previous => ({ ...previous, [side]: { ...previous[side], [edge]: day } }));
  }

  function periodFields(side: Side) {
    return <fieldset className="file-comparison-period">
      <legend>{periods[side]}（UTC）</legend>
      <label>開始日
        <input type="date" min={min} max={max} value={selected[side].start}
          aria-invalid={invalid} aria-describedby={invalid ? errorId : undefined}
          data-testid={'file-comparison-' + side + '-start'}
          onChange={event => choose(side, 'start', event.target.value)} />
      </label>
      <label>終了日
        <input type="date" min={min} max={max} value={selected[side].end}
          aria-invalid={invalid} aria-describedby={invalid ? errorId : undefined}
          data-testid={'file-comparison-' + side + '-end'}
          onChange={event => choose(side, 'end', event.target.value)} />
      </label>
    </fieldset>;
  }

  return <>
    <div className="file-comparison-periods">{periodFields('before')}{periodFields('after')}</div>
    <p className="validation file-comparison-status" id={errorId} role="status" data-testid="file-comparison-error">
      {invalid && issues[outcome.issue]}
    </p>
    {outcome.kind === 'ready' && <div className="file-comparison-result" data-testid="file-comparison-result">
      <p className="file-comparison-duration">各期 {outcome.beforeDays.length} 日間</p>
      <div className="file-comparison-metrics">
        {outcome.metrics.map(metric => <MetricCard key={metric.metric} comparison={metric} />)}
      </div>
      <ComparedDetails key={'details:' + JSON.stringify(selected)} ranges={outcome} changes={compareFileDetails(result, outcome)}
        search={result.report.medium === 'search_console'} />
      <div className="file-comparison-days">
        <DayChoice side="before" days={outcome.beforeDays} onDay={onDay}
          key={selected.before.start + ':' + selected.before.end} />
        <DayChoice side="after" days={outcome.afterDays} onDay={onDay}
          key={selected.after.start + ':' + selected.after.end} />
      </div>
    </div>}
  </>;
}

const detailNumbers = new Intl.NumberFormat('ja-JP', { signDisplay: 'exceptZero' });
const detailReasons = { 'no-day': '日付の行なし', 'no-detail': '明細行なし', missing: '欠測', provisional: '暫定' };
const detailPageSize = 10;
const evidencePageSize = 7;

function detailReading(value: DetailChange['before']) {
  return value.kind === 'confirmed' ? value.value.toLocaleString('ja-JP') + ' 件'
    : '保留（' + value.reasons.map(reason => detailReasons[reason]).join('・') + '）';
}

function dayReading(cell: ReturnType<DetailChange['cellAt']>) {
  if (typeof cell === 'string') return detailReasons[cell];
  if (cell.value === null) return '欠測';
  return BigInt(cell.value).toLocaleString('ja-JP') + ' 件' + (cell.finality === 'provisional' ? '（暫定）' : '（確定）');
}

type Ranges = { beforeDays: string[]; afterDays: string[] };

function DetailEvidence({ row, ranges }: { row: DetailChange; ranges: Ranges }) {
  const [start, setStart] = useState(0);
  const length = ranges.beforeDays.length;
  const end = Math.min(length, start + evidencePageSize);
  return <div className="file-detail-evidence">
    <div className="file-detail-pair">
      {(['before', 'after'] as const).map(side => <div key={side}>
        <strong>{periods[side]}（UTC）</strong>
        <dl>{ranges[side === 'before' ? 'beforeDays' : 'afterDays'].slice(start, end).map(date =>
          <div key={date}><dt>{date}</dt><dd>{dayReading(row.cellAt(date))}</dd></div>)}</dl>
      </div>)}
    </div>
    {length > evidencePageSize && <div className="file-report-pages">
      <span role="status">各期 {start + 1 === end ? end : (start + 1) + '～' + end} 日目 / 全 {length} 日</span>
      <button type="button" className="button secondary" disabled={start === 0}
        onClick={() => setStart(start - evidencePageSize)}>前の日付へ</button>
      <button type="button" className="button secondary" disabled={end === length}
        onClick={() => setStart(end)}>次の日付へ</button>
    </div>}
  </div>;
}

function ComparedDetails({ changes, ranges, search }: {
  changes: DetailChange[]; ranges: Ranges; search: boolean;
}) {
  const [filter, setFilter] = useState('');
  const [order, setOrder] = useState<DetailOrder>('decline');
  const [start, setStart] = useState(0);
  const [open, setOpen] = useState<string | null>(null);
  if (!changes.length) return <p className="file-report-status">選択期間に明細行はありません。</p>;
  const rows = orderedDetails(changes, filter, order);
  const visible = rows.slice(start, start + detailPageSize);
  const end = start + visible.length;

  function reset() {
    setStart(0);
    setOpen(null);
  }

  return <section className="file-detail-compare" data-testid="file-comparison-details">
    <h3>{search ? '検索語別のクリック数' : 'ページ別の閲覧数'}</h3>
    <p>同じ名前の明細を比較します。絞り込みはこの一覧だけに適用します。</p>
    <div className="file-detail-tools">
      <label>{search ? '検索語' : 'ページ名'}で絞り込む
        <input type="search" autoComplete="off" value={filter} onChange={event => {
          setFilter(event.target.value);
          reset();
        }} />
      </label>
      <label>並び順
        <select value={order} onChange={event => {
          const value = event.target.value;
          if (value === 'decline' || value === 'growth' || value === 'name') setOrder(value);
          reset();
        }}>
          <option value="decline">減少が大きい順</option>
          <option value="growth">増加が大きい順</option>
          <option value="name">明細名順</option>
        </select>
      </label>
    </div>
    <p role="status" className="file-report-status">全 {changes.length} 件中 {rows.length} 件が該当
      {rows.length > detailPageSize && ' · ' + (start + 1) + '～' + end + ' 件を表示'}</p>
    {visible.map(row => <div className="file-detail-item" key={row.label}>
      <button type="button" className="file-detail-toggle" aria-expanded={row.label === open}
        onClick={() => setOpen(row.label === open ? null : row.label)}>
        <bdi>{row.label}</bdi><span>{row.label === open ? '日別を閉じる' : '日別を見る'}</span>
      </button>
      <dl className="file-detail-values">
        <div><dt>前期</dt><dd>{detailReading(row.before)}</dd></div>
        <div><dt>後期</dt><dd>{detailReading(row.after)}</dd></div>
        <div><dt>増減</dt><dd>{row.delta === null ? '保留' : detailNumbers.format(row.delta) + ' 件'}</dd></div>
      </dl>
      {open === row.label && <DetailEvidence row={row} ranges={ranges} />}
    </div>)}
    {rows.length > detailPageSize && <div className="file-report-pages">
      <button type="button" className="button secondary" disabled={start === 0}
        onClick={() => { setStart(start - detailPageSize); setOpen(null); }}>前の比較へ</button>
      <button type="button" className="button secondary" disabled={end === rows.length}
        onClick={() => { setStart(end); setOpen(null); }}>次の比較へ</button>
    </div>}
  </section>;
}

function DayChoice({ side, days, onDay }: { side: Side; days: string[]; onDay: Props['onDay'] }) {
  const [day, setDay] = useState(days[0]);
  return <div className="file-comparison-day-choice">
    <label>{periods[side]}の根拠日
      <select value={day} onChange={event => setDay(event.target.value)}
        data-testid={'file-comparison-' + side + '-day'}>
        {days.map(value => <option value={value} key={value}>{value}</option>)}
      </select>
    </label>
    <button type="button" className="button secondary" onClick={() => onDay(day)}
      aria-label={periods[side] + 'の日別実績を表示'} data-testid={'file-comparison-' + side + '-open-day'}>
      日別実績を表示
    </button>
  </div>;
}

type Reading = { value: Fraction; text: string } | { value: null; text: string };

function countReading(value: PeriodCount, metric: 'clicks' | 'impressions' | 'views'): Reading {
  if (value.kind === 'confirmed') {
    return { value: { numerator: value.value, denominator: 1n }, text: numbers.format(value.value) + ' 件' };
  }
  const reasons = value.reasons.map(reason => reason === 'no-metric' && metric === 'impressions'
    ? '表示回数の列なし' : countReasons[reason]);
  return { value: null, text: '保留（' + reasons.join('・') + '）' };
}

function rateReading(value: PeriodRate): Reading {
  return value.kind === 'confirmed' ? { value: value.value, text: formatComparisonPercent(value.value) + '%' }
    : { value: null, text: '保留（' + rateReasons[value.reason] + '）' };
}

function barWidths(before: Fraction, after: Fraction): [number, number] {
  const first = before.numerator * after.denominator;
  const second = after.numerator * before.denominator;
  const max = first > second ? first : second;
  if (max === 0n) return [0, 0];
  // 変換後の整数は0〜1000に収まる。描画幅だけを小数第1位までに丸める。
  const width = (value: bigint) => value === 0n ? 0 : Math.max(0.1, Number((value * 1000n + max / 2n) / max) / 10);
  return [width(first), width(second)];
}

function signedCount(delta: bigint): string {
  if (delta > 0n) return '+' + numbers.format(delta);
  if (delta < 0n) return '−' + numbers.format(-delta);
  return '0';
}

function MetricCard({ comparison }: { comparison: ComparisonMetric }) {
  const { metric, delta } = comparison;
  const before = metric === 'ctr' ? rateReading(comparison.before) : countReading(comparison.before, metric);
  const after = metric === 'ctr' ? rateReading(comparison.after) : countReading(comparison.after, metric);
  const widths = before.value !== null && after.value !== null ? barWidths(before.value, after.value) : null;
  const change = delta === null ? '保留' : typeof delta === 'bigint'
    ? signedCount(delta) + ' 件' : formatComparisonPercent(delta, true) + ' ポイント';

  return <section className="file-comparison-metric" data-testid={'file-comparison-' + metric}>
    <h3>{metricNames[metric]}</h3>
    <dl>
      <dt>前期</dt><dd>{before.text}
        {widths !== null && <span className="file-comparison-track" aria-hidden="true">
          <span style={{ width: widths[0] + '%', minWidth: widths[0] ? 1 : 0 }} />
        </span>}
      </dd>
      <dt>後期</dt><dd>{after.text}
        {widths !== null && <span className="file-comparison-track file-comparison-track-after" aria-hidden="true">
          <span style={{ width: widths[1] + '%', minWidth: widths[1] ? 1 : 0 }} />
        </span>}
      </dd>
      <dt>増減</dt><dd>{change}</dd>
      {(metric === 'clicks' || metric === 'views') && <><dt>前期比</dt>
        <dd>{comparison.relative !== null ? formatComparisonPercent(comparison.relative, true) + '%'
          : before.value?.numerator === 0n ? '保留（前期0件）' : '保留'}</dd>
      </>}
    </dl>
  </section>;
}

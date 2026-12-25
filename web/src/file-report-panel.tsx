import { useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { ApiError } from './api.ts';
import type { Scope } from './contract.ts';
import { adjacentFileDay, fileRevision, isFileDayInPeriod, readFileReport,
  type FileDay, type FileMedium, type FileReportResult } from './file-report.ts';
import type { PeriodAccess } from './file-period-export.tsx';
import { FileComparison } from './file-comparison-panel.tsx';
import { correctionDifference, readFileRevisions, revisionDayGroups, revisionDaysForDetail,
  type FileRevisions, type RevisedDay } from './file-revisions.ts';
import './file-report.css';

export interface FileReportSelection {
  medium: FileMedium;
  specified: boolean;
  revisionInput: string;
}

interface Props {
  selection: FileReportSelection;
  onChange: (choice: FileReportSelection) => void;
  token: string;
  scope: Scope<'acquisition'>;
  onDenied: () => void;
}

type Status = { kind: 'ready'; result: FileReportResult }
  | { kind: 'compared'; revisions: FileRevisions }
  | { kind: 'idle' | 'loading' | 'invalid' | 'unavailable' };

const media = { search_console: 'Search Console', ga4: 'GA4' };
const finality = { provisional: '暫定', final: '確定' };
const heldReadings = { missing: '欠測', provisional: finality.provisional };
const numbers = new Intl.NumberFormat('ja-JP');
const signedNumbers = new Intl.NumberFormat('ja-JP', { signDisplay: 'exceptZero' });
const detailsPerPage = 20;

export function FileReportPanel({ token, scope, selection, onChange, onDenied }: Props) {
  const heading = useId();
  const revisionError = useId();
  const { medium, specified, revisionInput } = selection;
  const [status, setStatus] = useState<Status>({ kind: 'idle' });
  const active = useRef<AbortController | null>(null);

  useLayoutEffect(() => () => active.current?.abort(), []);

  function cancel() {
    active.current?.abort();
    active.current = null;
  }

  function clear() {
    cancel();
    setStatus({ kind: 'idle' });
  }

  function unavailable(error: unknown) {
    setStatus({ kind: 'unavailable' });
    if (error instanceof ApiError && error.code === 'denied') onDenied();
  }

  async function read(mode: 'single' | 'compare') {
    cancel();
    const revision = specified ? fileRevision(revisionInput) : undefined;
    if ((specified || mode === 'compare') && revision === undefined) {
      setStatus({ kind: 'invalid' });
      return;
    }

    const request = new AbortController();
    active.current = request;
    setStatus({ kind: 'loading' });
    const isCurrent = () => active.current === request && !request.signal.aborted;
    try {
      const next: Status = mode === 'compare' && revision !== undefined
        ? { kind: 'compared', revisions: await readFileRevisions(token, scope, medium, revision, request.signal) }
        : { kind: 'ready', result: await readFileReport(token, scope, medium, revision, request.signal) };
      if (isCurrent()) setStatus(next);
    } catch (error) {
      if (isCurrent()) unavailable(error);
    } finally {
      if (active.current === request) active.current = null;
    }
  }

  return <section className="panel file-report" aria-labelledby={heading}>
    <div className="panel-heading"><h2 id={heading}>ファイル取込の実績</h2></div>
    <p className="file-report-status">ここで見た実績は、原稿の引用元には追加されません。</p>
    <form className="file-report-controls" onSubmit={event => { event.preventDefault(); void read('single'); }}>
      <label>媒体
        <select value={medium} onChange={event => {
          clear();
          onChange({ ...selection, medium: event.target.value === 'ga4' ? 'ga4' : 'search_console' });
        }}>
          <option value="search_console">{media.search_console}</option>
          <option value="ga4">{media.ga4}</option>
        </select>
      </label>
      <label>照会する版
        <select value={specified ? 'specified' : 'latest'} onChange={event => {
          clear();
          onChange({ ...selection, specified: event.target.value === 'specified' });
        }}>
          <option value="latest">最新版</option>
          <option value="specified">指定版</option>
        </select>
      </label>
      {specified && <label>版番号
        <input value={revisionInput} inputMode="numeric" autoComplete="off"
          aria-invalid={status.kind === 'invalid'} aria-describedby={status.kind === 'invalid' ? revisionError : undefined}
          onChange={event => { clear(); onChange({ ...selection, revisionInput: event.target.value }); }} />
      </label>}
      <button type="submit" className="button secondary" disabled={status.kind === 'loading'}>実績を照会</button>
      {specified && <button type="button" className="button secondary" disabled={status.kind === 'loading'}
        onClick={() => void read('compare')}>最新版と比較</button>}
    </form>
    <div className="file-report-status" role="status">
      {status.kind === 'loading' && '実績を照会しています…'}
    </div>
    {status.kind === 'invalid' && <p className="validation" id={revisionError} role="alert">
      版番号は1から2,147,483,647までの整数で入力してください。
    </p>}
    {status.kind === 'unavailable' && <p className="validation" role="alert">実績を表示できません。</p>}
    {status.kind === 'ready' && <FileReportView result={status.result}
      token={token} scope={scope} onUnavailable={unavailable} />}
    {status.kind === 'compared' && <RevisionView revisions={status.revisions} />}
  </section>;
}

function FileReportView({ result, ...access }: { result: FileReportResult } & PeriodAccess) {
  const { report, acquired_at, available_at } = result;
  const [day, setDay] = useState(report.period_start);
  const daily = useRef<HTMLDivElement>(null);
  const moveToDay = useRef(false);

  function focusDay() {
    daily.current?.focus({ preventScroll: true });
    daily.current?.scrollIntoView({ block: 'start' });
  }

  function openDay(value: string) {
    if (value === day) return focusDay();
    moveToDay.current = true;
    setDay(value);
  }

  useLayoutEffect(() => {
    if (moveToDay.current) {
      moveToDay.current = false;
      focusDay();
    }
  }, [day]);

  const row = report.days.find(item => item.day === day);
  const previous = adjacentFileDay(report, day, -1);
  const next = adjacentFileDay(report, day, 1);

  return <div className="file-report-result">
    <dl className="file-report-meta">
      <FileSource report={report} single />
      <dt>取得日時（UTC）</dt><dd><FileTime stamp={acquired_at} /></dd>
      <dt>利用開始日時（UTC）</dt><dd><FileTime stamp={available_at} /></dd>
    </dl>
    <FileComparison {...access} result={result} onDay={openDay} />
    <div className="file-report-days">
      <label>観測日（UTC）
        <input type="date" min={report.period_start} max={report.period_end} value={day}
          onChange={event => {
            if (isFileDayInPeriod(report, event.target.value)) setDay(event.target.value);
          }} />
      </label>
      <button type="button" className="button secondary" disabled={!previous}
        onClick={() => previous && setDay(previous)}>前日</button>
      <button type="button" className="button secondary" disabled={!next}
        onClick={() => next && setDay(next)}>翌日</button>
    </div>
    <div ref={daily} tabIndex={-1} className="file-report-day" role="group" aria-label={`${day} の実績`}>
      {row ? <DayValues key={day} row={row} medium={report.medium} /> : <p>この日付の行はありません。</p>}
    </div>
  </div>;
}

function FileSource({ report, single }: { report: FileReportResult['report']; single: boolean }) {
  return <>
    <dt>出典</dt><dd>{media[report.medium]} · <bdi>{report.property_id}</bdi> · {report.region}</dd>
    <dt>{single ? '出典 ID・版' : '出典 ID'}</dt>
    <dd>{report.source_id}{single && ` · 第${report.revision}版`}</dd>
    <dt>観測期間（UTC）</dt><dd><time dateTime={report.period_start}>{report.period_start}</time> ～ <time dateTime={report.period_end}>{report.period_end}</time></dd>
  </>;
}

function FileTime({ stamp }: { stamp: string }) {
  return <time dateTime={stamp}>{stamp.slice(0, 10)} {stamp.slice(11, -1)}</time>;
}

function CellValue({ cell, empty }: { cell: FileDay['total']; empty: string }) {
  if (cell === null) return <>{empty}</>;
  if (cell.value === null) return <>欠測</>;
  return <><strong>{numbers.format(BigInt(cell.value))} 件</strong> <span>{finality[cell.finality]}</span></>;
}

function RevisionView({ revisions }: { revisions: FileRevisions }) {
  const { specified, latest, changes } = revisions;
  const { report } = specified;
  const same = report.revision === latest.report.revision;
  return <div className="file-report-result" data-testid="file-revisions">
    <h3>指定版と照会時の最新版</h3>
    <dl className="file-report-meta">
      <FileSource report={report} single={false} />
      {[specified, latest].map((item, i) => <div className="file-revision-time" key={i}>
        <dt>{i === 0 ? '指定版' : '最新版'} · 第{item.report.revision}版</dt>
        <dd>取得（UTC） <FileTime stamp={item.acquired_at} /><br />
          利用開始（UTC） <FileTime stamp={item.available_at} /></dd>
      </div>)}
    </dl>
    <p className="file-report-status" role="status">{same ? '指定版が最新版です。'
      : changes.length ? '変更の種類で日付を絞り込めます。同じ日が複数の種類に含まれることがあります。'
        : '版は異なりますが、日別の変更はありません。'}</p>
    {changes.length > 0 && <RevisionDays revisions={revisions} />}
  </div>;
}

const revisionLabels = { all: '全変更日', total: '総計', impressions: '検索の表示回数', details: '明細' };

type RevisionFilter = { kind: 'group'; index: number } | { kind: 'detail'; label: string };

function RevisionDays({ revisions }: { revisions: FileRevisions }) {
  const groups = revisionDayGroups(revisions);
  const [filter, setFilter] = useState<RevisionFilter>({ kind: 'group', index: 0 });
  const [day, setDay] = useState<string | undefined>(revisions.changes[0].day);
  const dayChoice = useRef<HTMLSelectElement>(null);
  const group = filter.kind === 'group' ? groups[filter.index]
    : { kind: 'detail' as const, label: filter.label, days: revisionDaysForDetail(revisions, filter.label) };
  const { days } = group;
  const byDetail = group.kind === 'detail';
  const index = days.findIndex(row => row.day === day);
  const selected = days[index];

  function selectFilter(next: number) {
    const matching = groups[next].days;
    setFilter({ kind: 'group', index: next });
    if (!matching.some(row => row.day === day)) setDay(matching[0]?.day);
  }

  function selectDetail(label: string) {
    setFilter({ kind: 'detail', label });
    dayChoice.current?.focus();
  }

  function showAllDetails() {
    selectFilter(groups.findIndex(item => item.kind === 'details'));
    dayChoice.current?.focus();
  }

  return <>
    <div className="file-revision-filters">
      {groups.map((item, i) => {
        const pressed = filter.kind === 'group' && filter.index === i;
        return <button type="button" key={item.kind} aria-pressed={pressed}
          className={pressed ? 'button primary' : 'button secondary'} onClick={() => selectFilter(i)}>
          {revisionLabels[item.kind]} {item.days.length} 日
        </button>;
      })}
    </div>
    <p className="file-report-status" role="status">
      {byDetail ? <bdi>{group.label}</bdi> : revisionLabels[group.kind]}
      {selected ? ` · ${index + 1} / ${days.length} 日` : 'に変更があった日はありません。'}
    </p>
    {selected && <>
      <div className="file-report-days">
        <label>変更日（UTC）
          <select ref={dayChoice} value={selected.day} onChange={event => setDay(event.target.value)}>
            {days.map(row => <option value={row.day} key={row.day}>{row.day}</option>)}
          </select>
        </label>
        {byDetail && <button type="button" className="button secondary" onClick={showAllDetails}>
          全明細に戻る
        </button>}
      </div>
      <RevisionValues key={selected.day + (byDetail ? ':detail' : '')} row={selected}
        medium={revisions.specified.report.medium} onDetail={byDetail ? undefined : selectDetail} />
    </>}
  </>;
}

function RevisionValues({ row, medium, onDetail }: {
  row: RevisedDay; medium: FileMedium; onDetail?: (label: string) => void;
}) {
  const search = medium === 'search_console';
  const metric = search ? 'クリック数' : '表示回数';
  function pair(before: FileDay['total'], after: FileDay['total'], empty: string) {
    const beforeEmpty = row.before ? empty : '日付の行なし';
    const afterEmpty = row.after ? empty : '日付の行なし';
    const difference = correctionDifference(before, after);
    const display = typeof difference === 'bigint' ? <strong>{signedNumbers.format(difference)} 件</strong> : `保留（${[
      difference.before && `指定版：${difference.before === 'absent' ? beforeEmpty : heldReadings[difference.before]}`,
      difference.after && `最新版：${difference.after === 'absent' ? afterEmpty : heldReadings[difference.after]}`,
    ].filter(Boolean).join('、')}）`;
    return <dl className="file-revision-pair">
      <div><dt>指定版</dt><dd><CellValue cell={before} empty={beforeEmpty} /></dd></div>
      <div><dt>最新版</dt><dd><CellValue cell={after} empty={afterEmpty} /></dd></div>
      <div className="file-revision-difference">
        <dt>訂正差（最新版−指定版）</dt>
        <dd>{display}</dd>
      </div>
    </dl>;
  }
  return <div className="file-report-day" role="group" aria-label={`${row.day} の版比較`}>
    <p className="file-report-status">訂正差は同じ観測日の版による値の差です。</p>
    <h4>{metric}（総計） · {row.totalChanged ? '変更あり' : '変更なし'}</h4>
    {pair(row.before?.total ?? null, row.after?.total ?? null, '総計行なし')}
    {search && (row.before?.impressions || row.after?.impressions) && <>
      <h4>検索の表示回数 · {row.impressionsChanged ? '変更あり' : '変更なし'}</h4>
      {pair(row.before?.impressions ?? null, row.after?.impressions ?? null, '表示回数の列なし')}
    </>}
    <h4>{search ? '検索語' : 'ページ'}別の明細 · 変更 {row.details.length} 件</h4>
    <DetailPages items={row.details}>{details => details.map(item => <div className="file-revision-detail" key={item.label}>
      <div className="file-revision-detail-heading">
        <bdi>{item.label}</bdi>
        {onDetail && <button type="button" className="button secondary"
          aria-label={`${item.label} の訂正日を表示`} onClick={() => onDetail(item.label)}>訂正日を表示</button>}
      </div>
      {pair(item.before, item.after, '明細行なし')}
    </div>)}</DetailPages>
  </div>;
}

function DetailPages<T>({ items, children }: { items: T[]; children: (details: T[]) => ReactNode }) {
  const [start, setStart] = useState(0);
  const details = items.slice(start, start + detailsPerPage);
  const end = start + details.length;
  return <>
    {children(details)}
    {items.length > detailsPerPage && <div className="file-report-pages">
      <button type="button" className="button secondary" disabled={start === 0}
        onClick={() => setStart(start - detailsPerPage)}>前の明細</button>
      <span role="status">明細 {start + 1}～{end} / {items.length} 件</span>
      <button type="button" className="button secondary" disabled={end === items.length}
        onClick={() => setStart(end)}>次の明細</button>
    </div>}
  </>;
}

function DayValues({ row, medium }: { row: FileDay; medium: FileMedium }) {
  const metric = medium === 'search_console' ? 'クリック数' : '表示回数';
  return <>
    <dl className="file-report-measures">
      <dt>{metric}（総計）</dt><dd><CellValue cell={row.total} empty="総計行なし" /></dd>
      {medium === 'search_console' && <>
        <dt>検索の表示回数</dt><dd><CellValue cell={row.impressions} empty="表示回数の列なし" /></dd>
      </>}
    </dl>
    {row.details.length > 0 && <DetailPages items={row.details}>{details =>
      <dl className="file-report-details" aria-label={`${metric}の明細`}>
      {details.map(({ label, cell }) => <div key={label}>
        <dt><bdi>{label}</bdi></dt><dd><CellValue cell={cell} empty="" /></dd>
      </div>)}
      </dl>}
    </DetailPages>}
  </>;
}

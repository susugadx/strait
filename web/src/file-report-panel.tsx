import { useId, useLayoutEffect, useRef, useState, type FormEvent } from 'react';
import { ApiError } from './api.ts';
import type { Scope } from './contract.ts';
import { adjacentFileDay, fileRevision, isFileDayInPeriod, readFileReport,
  type FileDay, type FileMedium, type FileReportResult } from './file-report.ts';
import type { PeriodAccess } from './file-period-export.tsx';
import { FileComparison } from './file-comparison-panel.tsx';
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
  | { kind: 'idle' | 'loading' | 'invalid' | 'unavailable' };

const media = { search_console: 'Search Console', ga4: 'GA4' };
const finality = { provisional: '暫定', final: '確定' };
const numbers = new Intl.NumberFormat('ja-JP');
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

  async function read(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    cancel();
    const revision = specified ? fileRevision(revisionInput) : undefined;
    if (specified && revision === undefined) {
      setStatus({ kind: 'invalid' });
      return;
    }

    const request = new AbortController();
    active.current = request;
    setStatus({ kind: 'loading' });
    const isCurrent = () => active.current === request && !request.signal.aborted;
    try {
      const result = await readFileReport(token, scope, medium, revision, request.signal);
      if (isCurrent()) setStatus({ kind: 'ready', result });
    } catch (error) {
      if (!isCurrent()) return;
      setStatus({ kind: 'unavailable' });
      if (error instanceof ApiError && error.code === 'denied') onDenied();
    } finally {
      if (active.current === request) active.current = null;
    }
  }

  return <section className="panel file-report" aria-labelledby={heading}>
    <div className="panel-heading"><h2 id={heading}>ファイル取込の実績</h2></div>
    <p className="file-report-status">ここで見た実績は、原稿の引用元には追加されません。</p>
    <form className="file-report-controls" onSubmit={event => void read(event)}>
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
    </form>
    <div className="file-report-status" role="status">
      {status.kind === 'loading' && '実績を照会しています…'}
    </div>
    {status.kind === 'invalid' && <p className="validation" id={revisionError} role="alert">
      版番号は1から2,147,483,647までの整数で入力してください。
    </p>}
    {status.kind === 'unavailable' && <p className="validation" role="alert">実績を表示できません。</p>}
    {status.kind === 'ready' && <FileReportView result={status.result}
      token={token} scope={scope} onUnavailable={error => {
        setStatus({ kind: 'unavailable' });
        if (error instanceof ApiError && error.code === 'denied') onDenied();
      }} />}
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
      <dt>出典</dt><dd>{media[report.medium]} · <bdi>{report.property_id}</bdi> · {report.region}</dd>
      <dt>出典 ID・版</dt><dd>{report.source_id} · 第{report.revision}版</dd>
      <dt>観測期間（UTC）</dt><dd><time dateTime={report.period_start}>{report.period_start}</time> ～ <time dateTime={report.period_end}>{report.period_end}</time></dd>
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

function FileTime({ stamp }: { stamp: string }) {
  return <time dateTime={stamp}>{stamp.slice(0, 10)} {stamp.slice(11, -1)}</time>;
}

function CellValue({ cell, empty }: { cell: FileDay['total']; empty: string }) {
  if (cell === null) return <>{empty}</>;
  if (cell.value === null) return <>欠測</>;
  return <><strong>{numbers.format(BigInt(cell.value))} 件</strong> <span>{finality[cell.finality]}</span></>;
}

function DayValues({ row, medium }: { row: FileDay; medium: FileMedium }) {
  const [page, setPage] = useState(0);
  const pages = Math.ceil(row.details.length / detailsPerPage);
  const start = page * detailsPerPage;
  const details = row.details.slice(start, start + detailsPerPage);
  const metric = medium === 'search_console' ? 'クリック数' : '表示回数';
  return <>
    <dl className="file-report-measures">
      <dt>{metric}（総計）</dt><dd><CellValue cell={row.total} empty="総計行なし" /></dd>
      {medium === 'search_console' && <>
        <dt>検索の表示回数</dt><dd><CellValue cell={row.impressions} empty="表示回数の列なし" /></dd>
      </>}
    </dl>
    {details.length > 0 && <dl className="file-report-details" aria-label={`${metric}の明細`}>
      {details.map(({ label, cell }) => <div key={label}>
        <dt><bdi>{label}</bdi></dt><dd><CellValue cell={cell} empty="" /></dd>
      </div>)}
    </dl>}
    {pages > 1 && <div className="file-report-pages">
      <button type="button" className="button secondary" disabled={page === 0}
        onClick={() => setPage(page - 1)}>前の明細</button>
      <span role="status">明細 {start + 1}～{start + details.length} / {row.details.length} 件</span>
      <button type="button" className="button secondary" disabled={page + 1 >= pages}
        onClick={() => setPage(page + 1)}>次の明細</button>
    </div>}
  </>;
}

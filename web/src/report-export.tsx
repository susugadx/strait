import { useLayoutEffect, useRef, useState } from 'react';
import { readWork } from './api.ts';
import { useReadFailure } from './read-access.ts';
import { drawReportChart } from './report-chart.ts';
import { reportCells, reportCsv, selectReportRows, type ReportCell, type ReportRows } from './report-rows.ts';
import { countLabel, versionRef, type SheetVersion, type SheetWork } from './sheet.ts';
import { goToSection } from './workspace.tsx';
import './report-export.css';

interface Props {
  token: string;
  work: SheetWork;
  saved: SheetVersion;
  frozen: boolean;
  onCheck: () => void;
  onMismatch: () => Promise<void>;
}

type Output = { format: 'csv' | 'png'; blob: Blob };
type Row = ReportRows['rows'][number];

function label(row: Row) {
  return (row.phase === 'before' ? '前期' : '後期') + ' · ' + (row.metric === 'events' ? 'イベント' : '実受付');
}

function download({ format, blob }: Output) {
  const link = document.createElement('a');
  const url = URL.createObjectURL(blob);
  try {
    link.href = url;
    link.download = 'strait-report.' + format;
    link.click();
  } finally {
    // ブラウザーに保存処理を渡してから解放する。
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}

function Preview({ detail, busy, save }: { detail: ReportRows; busy: boolean; save: (file: Output) => void }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const chart = useRef<HTMLCanvasElement>(null);
  const [csv] = useState(() => {
    const text = reportCsv(detail);
    return text && new Blob([text], { type: 'text/csv;charset=utf-8' });
  });
  const [png, setPng] = useState<Blob | null>();

  useLayoutEffect(() => {
    if (document.activeElement === document.body) heading.current?.focus();
    const canvas = chart.current!;
    let current = true;
    try {
      if (drawReportChart(canvas, detail)) {
        canvas.toBlob(blob => {
          if (current) setPng(blob);
        }, 'image/png');
      } else {
        setPng(null);
      }
    } catch {
      setPng(null);
    }
    return () => { current = false; };
  }, [detail]);

  return <div className="export-preview" data-testid="report-preview-content">
    <h3 ref={heading} tabIndex={-1}>プレビュー · 第 {detail.version.revision} 版 · 全 {detail.totalCount} 件中 {detail.selectedCount} 件</h3>
    <div className="export-columns">
      <div>
        <canvas ref={chart} hidden={!png} role="img" aria-label="選択した件数の比較図。数値と根拠は明細に記載" />
        {png === undefined && <p role="status">比較図を準備しています…</p>}
        {png === null && <p className="validation" role="status">比較図を作成できないため、PNGの保存を保留しました。</p>}
      </div>
      <div>
        <ul aria-label="選択した明細">
          {detail.rows.map(row => <li key={row.cell} data-testid="report-row" data-cell={row.cell}>
            <div className="export-line"><strong>{label(row)}</strong><b>{countLabel(row)}</b></div>
            <p className="export-definition">{row.definition}</p>
            <p>{row.startAt} 以上 ～ {row.endBefore} 未満 · UTC{row.utcOffset}</p>
            <p>{row.locator} · 第 {row.sourceRevision} 版 · {row.usageTerms}</p>
            <details>
              <summary>出典IDと取得日時</summary>
              <p>出典ID {row.sourceId}</p>
              <p>対象ID {row.subjectId}</p>
              <p>取得日時 {row.acquiredAt}</p>
              <p>公開日時 {row.publishedAt ?? '記載なし'}</p>
            </details>
          </li>)}
        </ul>
        <details>
          <summary>CSVに含む仕事の情報</summary>
          <p>事業ID {detail.scope.business_id}</p>
          <p>目的 {detail.scope.purpose}</p>
          <p>仕事ID {detail.scope.work_id}</p>
          <p>報告ID {detail.version.artifact_id}</p>
        </details>
      </div>
    </div>
    {!csv && <p className="validation" role="status">式として解釈される可能性のある値があるため、CSVの保存を保留しました。</p>}
    <p>社内比較専用です。顧客への提出や共有はできません。保存のたびに閲覧許可を確認します。確認後に許可が取り消されても、進行中の保存は完了する場合があります。保存したファイルは端末に残ります。</p>
    <div className="export-actions">
      <button type="button" className="button primary" data-testid="report-csv" disabled={busy || !csv}
        onClick={() => csv && save({ format: 'csv', blob: csv })}>CSVを保存</button>
      <button type="button" className="button primary" data-testid="report-png" disabled={busy || !png}
        onClick={() => png && save({ format: 'png', blob: png })}>PNGを保存</button>
    </div>
  </div>;
}

export function ReportExport({ token, work, saved, frozen, onCheck, onMismatch }: Props) {
  const readFailed = useReadFailure();
  const [cells, setCells] = useState(reportCells);
  const [preview, setPreview] = useState<ReportRows>();
  const [busy, setBusy] = useState(false);
  const [unavailable, setUnavailable] = useState(false);
  const [message, setMessage] = useState('');
  const active = useRef<AbortController | null>(null);
  const selection = { scope: work.scope, version: versionRef(saved), cells };
  const all = selectReportRows(work, { ...selection, cells: reportCells });

  // 接続、仕事、報告版の切替と親の再読込で、この操作欄は破棄される。
  useLayoutEffect(() => () => active.current?.abort(), []);

  function cancel() {
    active.current?.abort();
    active.current = null;
    setBusy(false);
    setPreview(undefined);
    setMessage('');
  }

  function select(next: readonly ReportCell[]) {
    cancel();
    setCells(next);
  }

  async function check(file?: Output) {
    if (frozen || unavailable || active.current) return;
    const expected = file ? preview : selectReportRows(work, selection);
    if (!expected) return;
    onCheck();
    const request = new AbortController();
    active.current = request;
    setBusy(true);
    setMessage('');
    const latest = await readWork(token, work.scope, request.signal).catch(readFailed);
    if (request.signal.aborted) return;
    active.current = null;
    setBusy(false);
    const checked = latest && selectReportRows(latest, selection);
    // 固定順で作った明細を全項目で照合。CSVが保留でも比較できる。
    if (!checked || JSON.stringify(checked) !== JSON.stringify(expected)) {
      setPreview(undefined);
      setUnavailable(true);
      await onMismatch();
      return;
    }
    if (!file) {
      setPreview(checked);
      return;
    }
    try {
      download(file);
      setMessage('ブラウザーのダウンロード履歴で保存結果を確認してください。');
    } catch {
      setMessage('保存を開始できませんでした。ブラウザーの設定を確認してください。');
    }
  }

  if (!all || frozen || unavailable) return null;
  return <section className="panel report-export" data-testid="report-export" aria-labelledby="export-heading">
    <div className="panel-heading">
      <div>
        <h2 id="export-heading">比較データの保存</h2>
        <p>第 {all.version.revision} 版で引用した資料から選びます。報告文と未保存の変更は含みません。</p>
      </div>
      <span className="pill">社内比較用</span>
    </div>
    <fieldset>
      <legend>保存する項目</legend>
      <div className="export-line">
        <label><input type="checkbox" data-testid="report-all" checked={cells.length === all.totalCount}
          ref={box => { if (box) box.indeterminate = cells.length > 0 && cells.length < all.totalCount; }}
          onChange={event => select(event.target.checked ? reportCells : [])} />全選択</label>
        <span aria-live="polite">全 {all.totalCount} 件中 {cells.length} 件を選択</span>
      </div>
      <div className="export-cells">
        {all.rows.map(row => <label key={row.cell}>
          <input type="checkbox" data-testid="report-cell" value={row.cell} checked={cells.includes(row.cell)}
            onChange={event => select(event.target.checked ? [...cells, row.cell] : cells.filter(id => id !== row.cell))} />
          <span>{label(row)}<b>{countLabel(row)}</b></span>
        </label>)}
      </div>
    </fieldset>
    <div className="export-actions">
      <button type="button" className="button primary" data-testid="report-preview" disabled={busy || !!preview || !cells.length}
        onClick={() => void check()}>プレビューを確認</button>
      <button type="button" className="button secondary" data-testid="report-edit"
        onClick={() => { cancel(); goToSection('editor'); }}>編集に戻る</button>
    </div>
    {preview && <Preview detail={preview} busy={busy} save={file => void check(file)} />}
    <p role="status">{busy ? '閲覧許可と保存版を確認しています…' : message}</p>
  </section>;
}

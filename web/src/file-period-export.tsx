import { useLayoutEffect, useRef, useState } from 'react';
import type { Scope } from './contract.ts';
import type { ComparisonPeriods } from './file-comparison.ts';
import { drawFilePeriods } from './file-period-chart.ts';
import { filePeriodCsv, selectFilePeriodRows, type FilePeriodRows } from './file-period-rows.ts';
import { readFileReport, type FileReportResult } from './file-report.ts';
import './file-period-export.css';

export interface PeriodAccess {
  token: string;
  scope: Scope<'acquisition'>;
  onUnavailable: (error: unknown) => void;
}

type Props = PeriodAccess & { result: FileReportResult; periods: ComparisonPeriods };
type Output = { format: 'csv' | 'png'; blob: Blob };

// 全行には、件数とクリック率の分子・分母も十進文字列で入る。
function comparable({ comparison: _, ...snapshot }: FilePeriodRows) {
  return JSON.stringify(snapshot);
}

function download(file: Output) {
  const anchor = document.createElement('a');
  const url = URL.createObjectURL(file.blob);
  try {
    anchor.href = url;
    anchor.download = 'strait-periods.' + file.format;
    anchor.click();
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}

function Preview({ rows, busy, save }: { rows: FilePeriodRows; busy: boolean; save: (file: Output) => void }) {
  const chart = useRef<HTMLCanvasElement>(null);
  const [png, setPng] = useState<Blob | null>();
  const [csv] = useState(() => {
    const text = filePeriodCsv(rows);
    return text && new Blob([text], { type: 'text/csv;charset=utf-8' });
  });
  useLayoutEffect(() => {
    let active = true;
    const canvas = chart.current!;
    try {
      if (drawFilePeriods(canvas, rows)) {
        canvas.toBlob(blob => { if (active) setPng(blob); }, 'image/png');
      } else setPng(null);
    } catch {
      setPng(null);
    }
    return () => { active = false; };
  }, [rows]);

  return <>
    <p data-testid="period-export-count">CSV は両期間の全 {rows.totalCount} 行（うち明細 {rows.detailCount} 件）を含みます。日別欄の表示ページに限りません。</p>
    <canvas ref={chart} role="img" aria-label="前期と後期の期間総計。数値は上の比較欄に記載" hidden={!png} />
    {png === undefined && <p role="status">比較図を作成しています…</p>}
    {png === null && <p className="validation">比較図を作成できないため、PNG の保存を保留しました。</p>}
    {!csv && <p className="validation">式として読まれる可能性がある値を含むため、CSV の保存を保留しました。</p>}
    <p>社内比較用です。保存のたびに閲覧許可を確認します。確認後に撤回されても進行中の保存は完了する場合があります。保存したファイルは端末に残ります。</p>
    <div className="period-export-buttons">
      <button type="button" className="button secondary" disabled={busy || !csv} data-testid="period-csv"
        onClick={() => csv && save({ format: 'csv', blob: csv })}>全行を CSV で保存</button>
      <button type="button" className="button secondary" disabled={busy || !png} data-testid="period-png"
        onClick={() => png && save({ format: 'png', blob: png })}>比較図を PNG で保存</button>
    </div>
  </>;
}

export function FilePeriodExport({ token, result, periods, scope, onUnavailable }: Props) {
  const [preview, setPreview] = useState<FilePeriodRows>();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const active = useRef<AbortController | null>(null);
  // 仕事・媒体・版・期間が変わるとこの操作欄と照会を破棄する。
  useLayoutEffect(() => () => active.current?.abort(), []);

  async function check(file?: Output) {
    if (active.current) return;
    const expected = file ? preview : selectFilePeriodRows(result, periods, scope);
    if (!expected) return;
    const request = new AbortController();
    active.current = request;
    setBusy(true);
    setMessage('');
    try {
      const current = await readFileReport(token, scope, expected.medium, expected.sourceRevision, request.signal);
      if (request.signal.aborted) return;
      const checked = selectFilePeriodRows(current, periods, scope);
      if (!checked || comparable(checked) !== comparable(expected)) {
        onUnavailable(undefined);
        return;
      }
      if (!file) setPreview(checked);
      else {
        try {
          download(file);
          setMessage('ブラウザーのダウンロード履歴で保存結果を確認してください。');
        } catch {
          setMessage('保存を開始できませんでした。ブラウザーの設定を確認してください。');
        }
      }
    } catch (error) {
      if (!request.signal.aborted) onUnavailable(error);
    } finally {
      if (!request.signal.aborted) {
        active.current = null;
        setBusy(false);
      }
    }
  }

  return <div className="period-export" data-testid="period-export">
    {preview ? <Preview rows={preview} busy={busy} save={file => void check(file)} />
      : <button type="button" className="button secondary" data-testid="period-preview"
        disabled={busy} onClick={() => void check()}>保存内容を確認</button>}
    <p role="status">{busy ? '閲覧許可と表示中の版を確認しています…' : message}</p>
  </div>;
}

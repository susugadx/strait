import { useLayoutEffect, useRef, useState } from 'react';
import { readWork } from './api.ts';
import { useReadFailure } from './read-access.ts';
import { periodLabel } from './model.ts';
import {
  reportCheckBasis, reportCheckInput, reportVerdict, sameReadingVersion, sameReportBasis,
  type CheckReading, type ReportCheckBasis,
} from './report-check.ts';
import { metricLabel, phaseLabel, type ReportRow } from './report-rows.ts';
import { countLabel, type Count, type Edit, type Selection, type SheetWork } from './sheet.ts';
import './report-check.css';

interface Props {
  work: SheetWork;
  selection: Selection;
  edit?: Edit;
  available: boolean;
  token: string;
  frozen: boolean;
  onCheck: () => void;
  onMismatch: () => Promise<void>;
}

const verdicts = { match: '一致', mismatch: '不一致', unknown: '比較できません' };
const labels = { editor: '編集中の引用', saved: '保存時の資料', latest: '最新の資料' };

function EvidenceRow({ context, editor, reading, input, note }: {
  context: keyof typeof labels; editor: CheckReading; reading: CheckReading; input: Count; note?: string;
}) {
  const { row, detail } = reading;
  const verdict = reportVerdict(input, editor, reading);
  const finality = row.cell === 'after.receptions' && (detail?.finality
    ? (detail.finality === 'final' ? '確定' : '暫定')
    : detail ? '明細は未取得' : '明細なし');
  return <li data-testid={'report-check-' + context} data-cell={row.cell} data-verdict={verdict}>
    <div className="report-check-line">
      <strong>{labels[context]}</strong>
      <span><b>{countLabel(row)}</b> · {verdicts[verdict]}</span>
    </div>
    {note && <p>{note}</p>}
    {finality && <p data-testid="report-check-finality">{finality}</p>}
    {verdict === 'unknown' && <p>編集中の引用と対象、期間、指標定義、単位、集計出典 ID のいずれかが異なります。</p>}
    <p>{row.definition}</p>
    <p>{periodLabel({ start_at: row.startAt, end_at: row.endBefore, time_zone: row.utcOffset })}</p>
    <p>{row.locator} · 第 {row.sourceRevision} 版</p>
    <p>出典 ID {row.sourceId} · 取得 {row.acquiredAt}</p>
    <p>対象 ID {row.subjectId} · 単位 {row.unit}</p>
    {detail && <p>受付明細 {detail.locator} · 第 {detail.sourceRevision} 版<br />
      出典 ID {detail.sourceId} · 取得 {detail.acquiredAt}</p>}
  </li>;
}

function Result({ basis, input }: { basis: ReportCheckBasis; input: Count }) {
  const { editor, saved, savedVersion, latest } = basis;
  const editorIsSaved = !!saved && sameReadingVersion(editor, saved);
  const editorIsLatest = !!latest && sameReadingVersion(editor, latest);
  const savedLabel = savedVersion && `報告 第 ${savedVersion.revision} 版の保存時の資料`;
  const editorNote = [
    editorIsSaved && savedLabel,
    editorIsLatest && '最新の資料',
  ].filter(Boolean).join(' · ');
  return <div className="report-check-result" data-testid="report-check-result" aria-live="polite">
    <p>{phaseLabel[editor.row.phase]} · {metricLabel[editor.row.metric]} · 入力 {countLabel(input)}</p>
    <ul>
      <EvidenceRow context="editor" reading={editor} editor={editor} input={input} note={editorNote} />
      {saved && !editorIsSaved && <EvidenceRow context="saved" reading={saved} editor={editor} input={input}
        note={savedVersion && `報告 第 ${savedVersion.revision} 版`} />}
      {latest && !editorIsLatest && <EvidenceRow context="latest" reading={latest} editor={editor} input={input} />}
    </ul>
  </div>;
}

export function ReportCheckPanel({ work, selection, edit, available, token, frozen, onCheck, onMismatch }: Props) {
  const readFailed = useReadFailure();
  const [phase, setPhase] = useState<ReportRow['phase'] | ''>('');
  const [metric, setMetric] = useState<ReportRow['metric'] | ''>('');
  const [state, setState] = useState('');
  const [value, setValue] = useState('');
  const [result, setResult] = useState<ReportCheckBasis>();
  const [busy, setBusy] = useState(false);
  const disclosure = useRef<HTMLDetailsElement>(null);
  const active = useRef<AbortController | null>(null);
  const cell = phase && metric ? `${phase}.${metric}` as const : undefined;
  const input = reportCheckInput(state, value);

  // 同じ選択に戻っても中止した応答は使わない。本文や仕事の再読でも結果を消す。
  useLayoutEffect(() => {
    setResult(undefined);
    setBusy(false);
    return () => {
      active.current?.abort();
      active.current = null;
    };
  }, [work, edit, token, frozen]);

  function cancel() {
    active.current?.abort();
    active.current = null;
    setResult(undefined);
    setBusy(false);
  }

  async function check() {
    if (frozen || !available || !input || !cell || active.current || !disclosure.current?.open) return;
    const request = new AbortController();
    active.current = request;
    onCheck();
    setResult(undefined);
    setBusy(true);

    const choice = { scope: work.scope, selection, edit, cell };
    const expected = reportCheckBasis(work, choice);
    const current = expected && await readWork(token, work.scope, request.signal).catch(readFailed);
    if (request.signal.aborted || !disclosure.current?.open) return;
    active.current = null;
    setBusy(false);
    const checked = current && reportCheckBasis(current, choice);
    if (!expected || !sameReportBasis(expected, checked)) {
      await onMismatch().catch(() => undefined);
      return;
    }
    setResult(checked);
  }

  return <details ref={disclosure} className="report-check" data-testid="report-check"
    onToggle={event => { if (!event.currentTarget.open) cancel(); }}>
    <summary onClick={() => { if (disclosure.current?.open) cancel(); }}>件数を照合</summary>
    <div className="report-check-body">
      <p>報告文のうち確認したい件数を1つ選んで入力してください。</p>
      {!available && <p role="status">編集中の引用を確認できるまで照合できません。</p>}
      <fieldset disabled={frozen || !available} className="report-check-fields">
        <legend>照合する項目</legend>
        <label>期間
          <select data-testid="report-check-phase" value={phase}
            onChange={event => { cancel(); setPhase(event.target.value as typeof phase); }}>
            <option value="">選ぶ</option>
            <option value="before">前期</option><option value="after">後期</option>
          </select>
        </label>
        <label>指標
          <select data-testid="report-check-metric" value={metric}
            onChange={event => { cancel(); setMetric(event.target.value as typeof metric); }}>
            <option value="">選ぶ</option>
            <option value="events">イベント</option><option value="receptions">実受付</option>
          </select>
        </label>
        <label>入力の種類
          <select data-testid="report-check-state" value={state}
            onChange={event => { cancel(); setState(event.target.value); }}>
            <option value="">選ぶ</option>
            <option value="measured">件数を入力</option><option value="not_acquired">未取得</option>
          </select>
        </label>
        {state === 'measured' && <label>件数
          <input type="text" inputMode="numeric" data-testid="report-check-value" value={value}
            aria-invalid={value !== '' && !input} onChange={event => { cancel(); setValue(event.target.value); }}
            onKeyDown={event => {
              if (event.key !== 'Enter' || event.nativeEvent.isComposing) return;
              event.preventDefault();
              void check();
            }} />
        </label>}
      </fieldset>
      {state === 'measured' && value !== '' && !input && <p className="validation" role="status">
        0から18446744073709551615までの整数を半角数字で入力してください。0以外は0で始めないでください。
      </p>}
      <button type="button" className="button secondary" data-testid="report-check-run"
        disabled={frozen || !available || !cell || !input || busy} onClick={() => void check()}>照合する</button>
      {busy && <p role="status">閲覧許可と資料を確認しています…</p>}
      <p>照合の対象は選んだ1項目です。本文のほかの記述や原因は、資料を見て確認してください。</p>
      {result && input && <Result basis={result} input={input} />}
    </div>
  </details>;
}

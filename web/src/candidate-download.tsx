import { useId, useLayoutEffect, useRef, useState } from 'react';
import { readWork } from './api.ts';
import { useReadFailure } from './read-access.ts';
import { candidateCsv } from './candidate-csv.ts';
import type { ComparisonTarget, Work } from './contract.ts';
import { comparisonCandidates, date, displayId } from './model.ts';
import './candidate-download.css';

interface Props {
  work: Work;
  filter: ComparisonTarget;
  token: string;
  onCheck: () => void;
  onMismatch: () => Promise<void>;
}

const messages = {
  idle: '',
  checking: '閲覧許可と候補の資料を確認しています…',
  started: 'ブラウザーのダウンロード履歴で保存結果を確認してください。',
  mismatch: '閲覧許可または表示中の資料を確認できなかったため、保存を中止しました。',
  failed: '保存を開始できませんでした。ブラウザーの設定を確認してください。',
};

export function CandidateDownload({ work, filter, token, onCheck, onMismatch }: Props) {
  const controlsId = useId();
  const readFailed = useReadFailure();
  const [open, setOpen] = useState(false);
  const [selected, setSelected] = useState('');
  const [status, setStatus] = useState<keyof typeof messages>('idle');
  const active = useRef<AbortController | null>(null);
  const candidates = comparisonCandidates(work.candidates, filter);
  const selectedId = selected || undefined;
  const recipients = selectedId ? candidates.filter(item => item.candidate_id === selectedId) : candidates;
  const ids = work.candidates.map(item => item.candidate_id);
  const shown = open && status !== 'mismatch' ? candidateCsv(work, filter, selectedId) : undefined;

  // 編集先の切替では親が再マウントする。表示中の資料が変わったときも前の確認を中止する。
  useLayoutEffect(() => {
    setStatus('idle');
    return () => {
      active.current?.abort();
      active.current = null;
    };
  }, [work.scope.business_id, work.scope.work_id, work.candidates, filter.region, filter.industry, token]);

  function cancel() {
    active.current?.abort();
    active.current = null;
    if (status !== 'mismatch') setStatus('idle');
  }

  function toggle() {
    if (open) cancel();
    else onCheck();
    setOpen(!open);
  }

  async function save() {
    if (shown === undefined || active.current) return;
    const request = new AbortController();
    active.current = request;
    setStatus('checking');
    try {
      const confirmed = await readWork(token, work.scope, request.signal)
        .then(current => request.signal.aborted ? undefined : candidateCsv(current, filter, selectedId))
        .catch(readFailed);
      if (request.signal.aborted) return;
      if (confirmed !== shown) {
        setStatus('mismatch');
        await onMismatch().catch(() => undefined);
        return;
      }

      const link = document.createElement('a');
      const url = URL.createObjectURL(new Blob([shown], { type: 'text/csv;charset=utf-8' }));
      try {
        link.href = url;
        link.download = 'strait-candidates.csv';
        link.click();
        setStatus('started');
      } finally {
        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
    } catch {
      if (!request.signal.aborted) setStatus('failed');
    } finally {
      if (active.current === request) active.current = null;
    }
  }

  const blocked = status === 'idle' && shown === undefined;
  const message = blocked ? '出力条件を満たさないため、この範囲は保存できません。' : messages[status];

  return <div className="candidate-download">
    <button type="button" className="button secondary" data-testid="candidate-export" aria-expanded={open}
      aria-controls={controlsId} onClick={toggle}>
      {open ? '候補CSVを閉じる' : '候補CSVを開く'}
    </button>
    <div id={controlsId} className="candidate-download-controls" hidden={!open}>
      {open && <>
        <p>社内比較用です。顧客への提出や外部共有はできません。保存のたびに閲覧許可を確認します。</p>
        <label>保存する候補
          <select data-testid="candidate-range" value={selected} disabled={status === 'mismatch'} onChange={event => {
            cancel();
            setSelected(event.target.value);
          }}>
            <option value="">表示中の全社</option>
            {candidates.map(item => {
              const sameName = candidates.filter(other => other.name === item.name).length > 1;
              return <option key={item.candidate_id} value={item.candidate_id}>{item.name}
                {sameName && ` ・ ID ${displayId(item.candidate_id, ids)}`}
              </option>;
            })}
          </select>
        </label>
        <p aria-live="polite">表示中の {candidates.length} 社中 {recipients.length} 社を選択</p>
        {shown !== undefined && <>
          <ul className="candidate-recipients" aria-label="保存する会社と出典">
            {recipients.map(item => <li key={item.candidate_id} data-testid="candidate-recipient" data-candidate-id={item.candidate_id}>
              <strong>{item.name}</strong><span>ID {displayId(item.candidate_id, ids)}</span>
              <div>確認日 {date(item.checked_at)} ・ 出典 {item.evidence.length} 件</div>
              {item.evidence.map(({ source, locator }, index) =>
                <div key={index} className="candidate-source">第{source.revision}版　{locator}</div>)}
            </li>)}
          </ul>
          <details>
            <summary data-testid="candidate-details">CSVの全19列を確認</summary>
            <pre data-testid="candidate-preview" role="region" aria-label="候補CSVのプレビュー" tabIndex={0}>{shown}</pre>
          </details>
        </>}
        <div className="candidate-download-action">
          <button type="button" className="button primary" data-testid="candidate-download"
            disabled={shown === undefined || status === 'checking'} onClick={() => void save()}>CSVを保存</button>
          <p data-testid="candidate-message" className={blocked || status === 'mismatch' || status === 'failed' ? 'validation' : undefined}
            role="status">{message}</p>
        </div>
      </>}
    </div>
  </div>;
}

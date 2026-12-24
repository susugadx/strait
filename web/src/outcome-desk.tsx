import { useId, useLayoutEffect, useState, type FormEvent } from 'react';
import {
  actionClock, actionTimeLabel, implementationOutcomes, outcomeCorrection, outcomeStatus, outcomeStatuses, type ActionEvent,
} from './actions.ts';
import type { Scope } from './contract.ts';
import { periodLabel } from './model.ts';
import { buildOutcome, startOutcome, type Outcome, type OutcomeEdit, type RecordOutcome } from './outcomes.ts';
import type { SheetPurpose } from './sheet.ts';
import './outcome-desk.css';

const metrics: Record<OutcomeEdit['metric'], string> = { receptions: '受付件数', visits: '訪問件数' };
const statusOptions: OutcomeEdit['status'][] = ['provisional', 'final', 'not_collected', 'failed', 'missing'];
const signedCount = new Intl.NumberFormat('ja-JP', { signDisplay: 'exceptZero' });

function countLabel(value: number | null) {
  return value === null ? '実測値なし' : value.toLocaleString('ja-JP') + ' 件';
}

function sourceLabel(item: Outcome) {
  return item.source_id + ' · 第 ' + item.source_revision + ' 版';
}

function hasCount(status: OutcomeEdit['status']) {
  return status === 'provisional' || status === 'final';
}

export function useOutcomeEditor(versionKey: string) {
  const [edits, setEdits] = useState(() => new Map<string, OutcomeEdit>());
  const [target, setTarget] = useState<{ versionKey: string; key: string; formId: string }>();
  const active = target?.versionKey === versionKey ? target.key : undefined;

  // 明示的に入力を開いたときだけ、最初の操作欄へ移動する。
  useLayoutEffect(() => {
    if (target) document.getElementById(target.formId)?.querySelector<HTMLElement>('select:not(:disabled)')?.focus();
  }, [target]);

  function close() {
    setTarget(undefined);
  }

  function discard(key = active) {
    if (!key) return;
    setEdits(all => {
      const next = new Map(all);
      next.delete(key);
      return next;
    });
    if (key === active) close();
  }

  return {
    active,
    key: (implementation: string, previous?: Outcome) => [
      versionKey, implementation, previous?.outcome_id ?? 'new', previous?.revision ?? 0,
    ].join('/'),
    open: (key: string, formId: string) => setTarget({ versionKey, key, formId }),
    close,
    discard,
    get: (key: string) => edits.get(key),
    update: (key: string, edit: OutcomeEdit) => setEdits(all => new Map(all).set(key, edit)),
  };
}

interface OutcomeDeskProps {
  scope: Scope<SheetPurpose>;
  event: ActionEvent;
  history: Outcome[];
  allowed: boolean;
  editor: ReturnType<typeof useOutcomeEditor>;
  frozen: boolean;
  clearNotice: () => void;
  submit: (request: RecordOutcome) => Promise<void>;
}

function OutcomeForm({ desk, inputKey, formId, previous }: {
  desk: OutcomeDeskProps;
  inputKey: string;
  formId: string;
  previous?: Outcome;
}) {
  const { scope, event, editor, frozen, allowed, clearNotice, submit } = desk;
  const [error, setError] = useState('');
  const edit = editor.get(inputKey) ?? startOutcome(previous);
  const measured = hasCount(edit.status);
  const locked = frozen || !allowed;

  function change(values: Partial<OutcomeEdit>) {
    if (locked) return;
    setError('');
    clearNotice();
    editor.update(inputKey, { ...edit, ...values });
  }

  function save(input: FormEvent<HTMLFormElement>) {
    input.preventDefault();
    if (locked) return;
    const request = buildOutcome(scope, event, edit, previous);
    if (typeof request === 'string') {
      setError(request);
      return;
    }
    setError('');
    void submit(request);
  }

  return <form className="draft-form outcome-form" id={formId} data-testid="outcome-form" autoComplete="off"
    aria-label={previous ? '観測結果の訂正' : '新しい観測結果'} onSubmit={save}>
    <div className="outcome-inputs">
      <label>指標
        <select name="metric" disabled={locked || !!previous} value={edit.metric}
          onChange={input => change({ metric: input.target.value as OutcomeEdit['metric'] })}>
          {Object.entries(metrics).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      <label>状態
        <select name="status" disabled={locked} value={edit.status}
          onChange={input => change({ status: input.target.value as OutcomeEdit['status'] })}>
          {statusOptions.map(value => <option key={value} value={value}>{outcomeStatuses[value]}</option>)}
        </select>
      </label>
    </div>
    {!previous && <p className="outcome-help" id={formId + '-period'}>
      実施日時以降に始まり、すでに終了した期間を入力してください。終了はサーバーの記録時刻で確認します。
      秒は空欄なら0秒です。小数点以下は6桁まで指定できます。
    </p>}
    <div className="outcome-inputs" role="group" aria-label="観測期間">
      <label>開始日時（含む）
        <input name="start" type={previous ? 'text' : 'datetime-local'} disabled={locked || !!previous}
          aria-describedby={previous ? undefined : formId + '-period'}
          value={edit.start} onChange={input => change({ start: input.target.value })} />
      </label>
      {!previous && <label>開始の秒（任意）
        <input name="startSeconds" inputMode="decimal" placeholder="例 15.000001" disabled={locked}
          aria-describedby={formId + '-period'} value={edit.startSeconds ?? ''}
          onChange={input => change({ startSeconds: input.target.value })} />
      </label>}
      <label>終了日時（含まない）
        <input name="end" type={previous ? 'text' : 'datetime-local'} disabled={locked || !!previous}
          aria-describedby={previous ? undefined : formId + '-period'}
          value={edit.end} onChange={input => change({ end: input.target.value })} />
      </label>
      {!previous && <label>終了の秒（任意）
        <input name="endSeconds" inputMode="decimal" placeholder="例 30" disabled={locked}
          aria-describedby={formId + '-period'} value={edit.endSeconds ?? ''}
          onChange={input => change({ endSeconds: input.target.value })} />
      </label>}
    </div>
    <div className="outcome-inputs">
      <label>観測資料のUTCとの時差
        <input name="zone" type="text" placeholder="例 +09:00" disabled={locked || !!previous} spellCheck={false}
          value={edit.zone} onChange={input => change({ zone: input.target.value })} />
      </label>
      {measured && <label>実測件数
        <input name="value" inputMode="numeric" disabled={locked} value={edit.value}
          onChange={input => change({ value: input.target.value })} />
      </label>}
    </div>
    <label>{measured ? '確認した資料と注記' : '取得できなかった理由'}（2,000文字以内）
      <textarea name="note" rows={3} disabled={locked} value={edit.note}
        onChange={input => change({ note: input.target.value })} />
    </label>
    {error && <p className="validation" role="alert">{error}</p>}
    <div className="outcome-controls">
      <button type="submit" className="button primary" data-testid="outcome-save" disabled={locked}>
        {previous ? '訂正を保存' : '結果を記録'}
      </button>
      <button type="button" className="button secondary" disabled={locked} onClick={() => {
        editor.discard(inputKey);
        clearNotice();
        document.getElementById(formId + '-open')?.focus();
      }}>入力を破棄</button>
    </div>
  </form>;
}

function OutcomeCorrection({ item, comparison }: {
  item: Outcome; comparison: NonNullable<ReturnType<typeof outcomeCorrection>>;
}) {
  const { latest, before, after, delta, changes } = comparison;
  const labels = [
    changes.status && '状態', changes.count && '実測件数', changes.source && '申告資料', changes.note && '注記',
  ].filter(Boolean);
  return <details className="outcome-stale" data-testid="outcome-comparison">
    <summary>最新版（第 {latest.revision} 版）と比較{labels.length ? ' · ' + labels.join('・') : ''}</summary>
    <p className="outcome-help">同じ観測期間の訂正 · 第 {item.revision} 版 → 第 {latest.revision} 版</p>
    {changes.status && <p>状態　{outcomeStatuses[before]} → {outcomeStatuses[after]}</p>}
    {changes.count && <p>実測件数　{countLabel(item.value)} → {countLabel(latest.value)}</p>}
    {changes.source && <p>申告資料　{sourceLabel(item)} → {sourceLabel(latest)}</p>}
    {changes.note && <div>
      <p className="outcome-note">第 {item.revision} 版の注記　{item.note}</p>
      <p className="outcome-note">第 {latest.revision} 版の注記　{latest.note}</p>
    </div>}
    {labels.length === 0 && <p>状態・実測件数・申告資料・注記は同じです。</p>}
    {delta !== null && <p data-testid="outcome-delta">確定件数の訂正差　{signedCount.format(delta)} 件</p>}
  </details>;
}

export function OutcomeDesk(desk: OutcomeDeskProps) {
  const { event, history, allowed, editor, frozen, clearNotice } = desk;
  const id = useId();
  if (event.disposition !== 'accepted' || !event.implementation_id) return null;
  const implementation = event.implementation_id;
  const { outcomes, latest } = implementationOutcomes(history, implementation);
  const clock = actionClock();

  function controls(suffix: string, previous?: Outcome) {
    const formId = id + '-' + suffix;
    const key = editor.key(implementation, previous);
    const active = editor.active === key;
    return <>
      <button type="button" id={formId + '-open'} data-testid={previous ? 'outcome-correct' : 'outcome-new'}
        className="button secondary" aria-expanded={active} aria-controls={active ? formId : undefined}
        aria-describedby={previous ? formId + '-summary' : undefined} disabled={frozen} onClick={() => {
          clearNotice();
          if (active) editor.close();
          else editor.open(key, formId);
        }}>
        {active ? '入力欄を閉じる' : previous ? '訂正する' : '新しい結果を記録'}
        {editor.get(key) && '（編集中）'}
      </button>
      {active && <OutcomeForm desk={desk} inputKey={key} formId={formId} previous={previous} />}
    </>;
  }

  return <section className="outcome-desk" aria-labelledby={id + '-heading'}>
    <h4 id={id + '-heading'}>観測した結果</h4>
    {!outcomes.length && <p>この施策の結果はまだ記録されていません。</p>}
    {outcomes.length > 0 && <ol className="outcome-history" aria-label="観測結果の履歴">
      {outcomes.map(item => {
        const suffix = item.outcome_id + '-' + item.revision;
        const newest = latest.get(item.outcome_id);
        const current = newest?.revision === item.revision;
        const comparison = outcomeCorrection(item, newest);
        const summaryId = id + '-' + suffix + '-summary';
        const editKey = editor.key(implementation, item);
        const staleEdit = allowed && !current ? editor.get(editKey) : undefined;
        return <li key={suffix} data-testid="outcome-event" data-outcome-id={item.outcome_id} data-revision={item.revision}>
          <div id={summaryId} tabIndex={-1}>
            <div className="outcome-summary">
              <strong>{metrics[item.metric]}</strong>
              <span className="outcome-status">{outcomeStatuses[outcomeStatus(item)]}</span>
              {item.value !== null && <span className="outcome-count">{countLabel(item.value)}</span>}
              <span className="outcome-version">第 {item.revision} 版{current && '（最新）'}</span>
            </div>
            <p className="outcome-help">{periodLabel(item.period)}</p>
            <p className="outcome-help">観測ID {item.outcome_id}</p>
          </div>
          <p className="outcome-note">{item.note}</p>
          <p className="outcome-help">記録日時　<time dateTime={item.observed_at} title={item.observed_at}>
            {actionTimeLabel(clock, item.observed_at)}
          </time></p>
          <p className="outcome-help">申告資料 {sourceLabel(item)}</p>
          {comparison && <OutcomeCorrection item={item} comparison={comparison} />}
          {allowed && current && controls(suffix, item)}
          {staleEdit && <details className="outcome-stale" data-testid="outcome-stale">
            <summary>以前の版に未保存の訂正があります</summary>
            <p>最新の版から訂正を開き、内容を確認してください。</p>
            <p>{outcomeStatuses[staleEdit.status]}{hasCount(staleEdit.status) && staleEdit.value && ' · ' + staleEdit.value + ' 件'}</p>
            <p className="outcome-note">{staleEdit.note}</p>
            <button type="button" className="button secondary" disabled={frozen} onClick={() => {
              document.getElementById(summaryId)?.focus();
              editor.discard(editKey);
            }}>未保存の訂正を破棄</button>
          </details>}
        </li>;
      })}
    </ol>}
    {allowed ? controls('new') : <p className="outcome-help">結果は閲覧のみです。</p>}
  </section>;
}

import { useLayoutEffect, useState, type FormEvent, type ReactNode } from 'react';
import { OutcomeDesk, type useOutcomeEditor } from './outcome-desk.tsx';
import type { RecordOutcome } from './outcomes.ts';
import {
  actionClock, actionTimeLabel, buildAction, dueActionGroups, dueActions, dueActionsForWork, isDue, judgments, lastAction,
  outcomeStatuses, reviewField, startAction, type ActionEdit, type ActionEvent, type ActionHistory, type RecordAction,
} from './actions.ts';
import { displayId, draftLabel, isLatest } from './model.ts';
import { editorKey, kindOf, kinds, type SheetVersion, type SheetWork } from './sheet.ts';
import { goToSection } from './workspace.tsx';

// 読取中に表示を外しても、手入力だけを仕事・保存版・施策ごとに保持する。
export function useActionEditor(versionKey: string) {
  const [edits, setEdits] = useState<Record<string, ActionEdit | undefined>>({});
  const [target, select] = useState<string>();
  // 利用者が選んだときだけ移動し、読み直して同じ欄を再表示したときは移動しない。
  useLayoutEffect(() => {
    if (target) document.getElementById('disposition')?.focus();
  }, [target]);
  const key = (id: string) => `${versionKey}/${id}`;
  const close = () => select(undefined);
  function discard(id = target) {
    if (id) setEdits(all => ({ ...all, [key(id)]: undefined }));
    if (id === target) close();
  }
  return {
    target, select, close, discard,
    get: (id: string) => edits[key(id)],
    update: (id: string, edit: ActionEdit) => setEdits(all => ({ ...all, [key(id)]: edit })),
  };
}

function Time({ stamp, clock }: { stamp: string; clock: Intl.DateTimeFormat }) {
  return <time dateTime={stamp} title={stamp}>{actionTimeLabel(clock, stamp)}</time>;
}

export function ActionSummary({ saved, now }: { saved: SheetVersion; now: number }) {
  if (!saved.actions.length) return null;
  const due = saved.actions.filter(item => isDue(item, now)).length;
  return <small>施策 {saved.actions.length} 件{due > 0 && <strong className="due"> · 確認期日到来 {due} 件</strong>}</small>;
}

const dueFilters = [
  ['all', 'すべて'], ['deferred', '保留の再確認'], ['accepted', '実施後の効果確認'],
  ['unrecorded', '結果未記録'], ['unconfirmed', '未確定の結果あり'],
] as const;

function DueActions({ due, clock, describe, open, frozen = false }: {
  due: ReturnType<typeof dueActions>;
  clock: Intl.DateTimeFormat;
  describe: (event: ActionEvent) => { id: string; version?: string };
  open: (event: ActionEvent) => void;
  frozen?: boolean;
}) {
  const [filter, setFilter] = useState<(typeof dueFilters)[number][0]>('all');
  const rows = dueActionGroups(due);
  const visible = rows[filter];
  return <>
    <div className="action-heading" role="group" aria-label="期日の絞り込み">
      {dueFilters.map(([value, label]) => (
        <button key={value} type="button" className={filter === value ? 'button primary' : 'button secondary'}
          aria-pressed={filter === value} onClick={() => setFilter(value)}>
          {label} {rows[value].length}件
        </button>
      ))}
    </div>
    {visible.length === 0 ? <p>該当する施策はありません。</p> : <ul>
      {visible.map(({ event, results }) => {
        const counts = (Object.keys(outcomeStatuses) as (keyof typeof outcomeStatuses)[])
          .flatMap(status => results[status] ? [outcomeStatuses[status] + ' ' + results[status] + '件'] : []);
        const { id, version } = describe(event);
        return <li key={event.action_id} data-testid="due-action" data-action-id={event.action_id}
          data-artifact-id={event.artifact_id} data-revision={event.revision}>
          {version && <div>{version}</div>}
          <div className="action-heading">
            <strong className="due">{event.disposition === 'deferred' ? '保留期限到来' : '効果確認期日到来'}</strong>
            <Time clock={clock} stamp={event.review_at} />
            <button type="button" className="button secondary" disabled={frozen}
              aria-label={version && version + 'の施策 ' + id + 'へ移動'} onClick={() => open(event)}>
              施策 {id}へ移動
            </button>
          </div>
          <p>{event.note}</p>
          {event.disposition === 'accepted' && <div>
            {counts.length ? '確認する結果あり · ' + counts.join(' · ') : '結果未記録'}
          </div>}
        </li>;
      })}
    </ul>}
  </>;
}

export function WorkDueActions({ work, now, frozen, open }: {
  work: SheetWork; now: number; frozen: boolean; open: (event: ActionEvent) => void;
}) {
  const due = dueActionsForWork(work, now);
  const artifacts = work.drafts.map(saved => saved.artifact_id);
  const idsByVersion = new Map(work.drafts.map(saved => [
    editorKey(saved), saved.actions.map(history => lastAction(history).action_id),
  ] as const));
  function describe(event: ActionEvent) {
    const kind = work.scope.purpose === 'acquisition' ? '原稿' : '報告';
    return {
      id: displayId(event.action_id, idsByVersion.get(editorKey(event)) ?? []),
      version: kind + ' ' + displayId(event.artifact_id, artifacts) + ' · 第 ' + event.revision + ' 版',
    };
  }
  return <details className="action-desk" data-testid="work-due-actions">
    <summary>仕事全体で期日が来た施策（{due.length}件）</summary>
    <DueActions due={due} clock={actionClock()} describe={describe} open={open} frozen={frozen} />
  </details>;
}

function History({ history, now, id, clock }: {
  history: ActionHistory; now: number; id: string; clock: Intl.DateTimeFormat;
}) {
  const current = lastAction(history);
  return <>
    <div className="action-heading">
      <strong>施策 {id}</strong>
      <span className="pill" data-testid="action-state">{judgments[current.disposition]}</span>
      {isDue(history, now) && <strong className="due" data-testid="action-due">確認期日到来</strong>}
    </div>
    <ol>
      {history.map((event, index) => <li key={event.disposition} data-testid="action-event" data-disposition={event.disposition}>
        <div>{judgments[event.disposition]}を記録 · <Time clock={clock} stamp={event.recorded_at} /></div>
        <p>{event.note}</p>
        {event.performed_at && <div>実施日時　<Time clock={clock} stamp={event.performed_at} /></div>}
        {event.review_at && <div data-testid={index === history.length - 1 ? 'action-review' : undefined}>
          {event.disposition === 'accepted' ? '効果確認' : '保留期限'}　<Time clock={clock} stamp={event.review_at} />
        </div>}
      </li>)}
    </ol>
  </>;
}

interface DeskProps {
  saved: SheetVersion;
  work: SheetWork;
  editor: ReturnType<typeof useActionEditor>;
  outcomeEditor: ReturnType<typeof useOutcomeEditor>;
  frozen: boolean;
  clearNotice: () => void;
  submit: (change: RecordAction | RecordOutcome) => Promise<void>;
  message: ReactNode;
  now: number;
}

function ActionForm({ id, desk, timeZone }: { id: string; desk: DeskProps; timeZone: string }) {
  const { saved, work, editor, frozen, submit, clearNotice } = desk;
  const [error, setError] = useState('');
  const edit = editor.get(id) ?? startAction(id, timeZone);
  const zoneChanged = edit.disposition !== 'rejected' && edit.timeZone !== timeZone;
  const dateField = reviewField(edit.disposition);
  function change(values: Partial<ActionEdit>) {
    if (frozen) return;
    setError('');
    clearNotice();
    editor.update(id, { ...edit, ...values });
  }
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (frozen) return;
    const request = buildAction(work, saved, id, edit, Date.now());
    if (typeof request === 'string') {
      // 送信の直前に端末の設定が変わった場合も、案内と履歴を更新する。
      if (timeZone !== Intl.DateTimeFormat().resolvedOptions().timeZone) editor.update(id, edit);
      return setError(request);
    }
    setError('');
    void submit(request);
  }
  return <form className="draft-form" autoComplete="off" aria-label="施策の記録" onSubmit={save}>
    <label>判断
      <select id="disposition" disabled={frozen} value={edit.disposition} onChange={event => {
        const disposition = event.target.value;
        if (disposition === 'deferred' || disposition === 'accepted' || disposition === 'rejected') change({ disposition });
      }}>
        {id === 'new' && <option value="deferred">{judgments.deferred}</option>}
        <option value="accepted">{judgments.accepted}</option>
        <option value="rejected">{judgments.rejected}</option>
      </select>
    </label>
    <label>施策と判断の理由（2,000文字以内）
      <textarea id="action-note" disabled={frozen} rows={3} value={edit.note} onChange={event => change({ note: event.target.value })} />
    </label>
    {zoneChanged && <div className="reference-choice">
      <p>入力時のタイムゾーンは {edit.timeZone} です。端末の設定を元に戻すか、日時を入れ直してください。</p>
      <button className="button secondary" type="button" disabled={frozen}
        onClick={() => change({ timeZone, performed: '', deadline: '', review: '' })}>
        すべての日時を消して {timeZone} で入力
      </button>
    </div>}
    {edit.disposition === 'accepted' && <label>実施日時
      <input id="performed-at" type="datetime-local" disabled={frozen || zoneChanged} value={edit.performed}
        onChange={event => change({ performed: event.target.value })} />
    </label>}
    {edit.disposition !== 'rejected' && <label>{edit.disposition === 'deferred' ? '保留期限' : '効果確認の期日'}
      <input id="review-at" type="datetime-local" disabled={frozen || zoneChanged} value={edit[dateField]}
        onChange={event => change({ [dateField]: event.target.value })} />
    </label>}
    {error && <p className="validation" role="alert">{error}</p>}
    <div className="action-heading">
      <button type="submit" data-testid="save-action" className="button primary" disabled={frozen || zoneChanged}>
        第 {saved.revision} 版に{judgments[edit.disposition]}を記録
      </button>
      <button type="button" data-testid="cancel-action" className="button secondary" disabled={frozen} onClick={() => {
        editor.discard();
        clearNotice();
        document.getElementById('open-' + id)?.focus();
      }}>入力を破棄</button>
    </div>
  </form>;
}

function UnsavedAction({ edit, frozen, discard }: { edit: ActionEdit; frozen: boolean; discard: () => void }) {
  return <div className="reference-choice" data-testid="unsaved-action">
    <p>別の操作で判断済みのため、追記できません。次の入力は履歴に含まれていません。</p>
    <p>未保存の判断 · {judgments[edit.disposition]}（{edit.timeZone}）</p>
    <label>未保存のメモ<textarea readOnly value={edit.note} /></label>
    {edit.performed && <p>実施日時　<span>{edit.performed}</span></p>}
    {edit.review && <p>効果確認の期日　<span>{edit.review}</span></p>}
    <button type="button" disabled={frozen} className="button secondary" onClick={event => {
      event.currentTarget.closest('article')?.focus();
      discard();
    }}>この施策の未保存の入力を破棄</button>
  </div>;
}

export function ActionDesk(desk: DeskProps) {
  const { saved, work, editor, frozen, message, clearNotice, now } = desk;
  const clock = actionClock();
  const timeZone = clock.resolvedOptions().timeZone;
  const ids = saved.actions.map(item => lastAction(item).action_id);
  function controls(id: string) {
    if (!work.canRecordAction) return null;
    const active = editor.target === id;
    return <>
      <button type="button" className="button secondary" data-testid={id === 'new' ? 'new-action' : 'resolve-action'}
        id={'open-' + id} disabled={frozen} aria-expanded={active} onClick={() => {
          clearNotice();
          if (active) editor.close();
          else editor.select(id);
        }}>
        {active ? '入力欄を閉じる' : id === 'new' ? '＋ 新しい施策を記録' : '実施・見送りを追記'}
        {editor.get(id) && '（編集中）'}
      </button>
      {active && <ActionForm id={id} desk={desk} timeZone={timeZone} />}
    </>;
  }
  return <section className="action-desk" aria-labelledby="action-heading" data-testid="action-desk"
    data-artifact-id={saved.artifact_id} data-revision={saved.revision}>
    <h3 id="action-heading">施策の記録 · {kinds[kindOf(saved.draft)]} · {draftLabel(saved, work.drafts)}
      <span> 第 {saved.revision} 版（{isLatest(saved, work.drafts) ? '最新の保存版' : '以前の保存版'}）</span>
    </h3>
    <p>保存済みの内容が対象です。投稿・送信・計測は行いません。</p>
    <p>日時は端末の現地時刻（{timeZone}）です。</p>
    {message}
    <section aria-labelledby="due-actions-heading" data-testid="due-actions">
      <h4 id="due-actions-heading">期日が来た施策</h4>
      <DueActions key={editorKey(saved)} due={dueActions(saved.actions, work.outcomes, now)} clock={clock}
        describe={event => ({ id: displayId(event.action_id, ids) })}
        open={event => goToSection('action-' + event.action_id)} />
    </section>
    {saved.actions.map(history => {
      const { action_id, disposition } = lastAction(history);
      const unsaved = editor.get(action_id);
      return <article key={action_id} id={'action-' + action_id} tabIndex={-1}
        data-testid="action-item" data-action-id={action_id} data-disposition={disposition}>
        <History clock={clock} history={history} now={now} id={displayId(action_id, ids)} />
        {disposition === 'accepted' && <OutcomeDesk event={lastAction(history)} scope={work.scope}
          allowed={work.canRecordOutcome} editor={desk.outcomeEditor} history={work.outcomes}
          frozen={frozen} clearNotice={clearNotice} submit={desk.submit} />}
        {disposition === 'deferred' ? controls(action_id) : unsaved && work.canRecordAction &&
          <UnsavedAction edit={unsaved} frozen={frozen} discard={() => {
            if (editor.target === action_id) clearNotice();
            editor.discard(action_id);
          }} />}
      </article>;
    })}
    {!saved.actions.length && <p>この版の記録はまだありません。</p>}
    {work.canRecordAction ? controls('new') : <p>施策は閲覧のみです。</p>}
  </section>;
}

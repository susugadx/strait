import { useId, useLayoutEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { ApiError, matchesScope, resultOf } from './api.ts';
import type { Work } from './contract.ts';
import { periodLabel } from './model.ts';
import { researchId, researchReceipt, researchRequest, researchStatus } from './research-state.ts';
import type { ResearchRequest, ResearchStatus } from './research-state.ts';
import './research-desk.css';

interface Props {
  work: Work;
  token: string;
  frozen: boolean;
  onDenied: () => void;
}

type Notice = { kind: 'status' | 'error' | 'denied'; text: string };
type Operation = 'request' | 'read';

const labels: Record<ResearchStatus['state'], string> = {
  pending: '処理待ち',
  leased: '処理中',
  unknown: '結果不明',
  done: '確認完了',
};

export function ResearchDesk(props: Props) {
  const { business_id, work_id, purpose } = props.work.scope;
  return <WorkResearch key={`${business_id}/${purpose}/${work_id}/${props.token}`} {...props} />;
}

function WorkResearch({ work, token, frozen, onDenied }: Props) {
  const id = useId();
  const active = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState<Operation | null>(null);
  const [retry, setRetry] = useState<ResearchRequest | null>(null);
  const [confirming, setConfirming] = useState<'create' | 'forget' | null>(null);
  const [lookup, setLookup] = useState({ input: '', hidden: false });
  const [status, setStatus] = useState<ResearchStatus | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);

  const conditions = retry ?? work;

  useLayoutEffect(() => () => active.current?.abort(), []);
  useLayoutEffect(() => {
    if (!frozen) return;
    active.current?.abort();
    active.current = null;
    setBusy(null);
    setConfirming(null);
    // 一時的なロックで照会内容は破棄し、同じ接続・仕事の入力だけを保持する。
    setStatus(null);
    setNotice(value => value?.kind === 'status' ? null : value);
  }, [frozen]);

  function begin(operation: Operation) {
    if (frozen || active.current) return null;
    const controller = new AbortController();
    active.current = controller;
    setConfirming(null);
    setBusy(operation);
    setStatus(null);
    setNotice(null);
    return controller;
  }

  function finish(controller: AbortController) {
    if (active.current !== controller) return;
    active.current = null;
    setBusy(null);
  }

  function denied(operation: Operation) {
    // 別の依頼の拒否からは、照会欄の ID が今も有効かを判断できない。
    const previous = operation === 'request' && researchId(lookup.input);
    setLookup(previous ? { input: previous, hidden: true } : { input: '', hidden: false });
    setStatus(null);
    setNotice({ kind: 'denied', text: operation === 'request'
      ? '今回の依頼の受付を確認できません。比較条件と許可を確認してください。'
      : 'この受付を利用できません。仕事の許可と受付 ID を確認してください。' });
    onDenied();
  }

  async function submit() {
    if (!retry && confirming !== 'create') return;
    const controller = begin('request');
    if (!controller) return;
    const request = researchRequest(work, retry);
    // 中断で応答を受け取れなくても、次の受付は元の要求を使う。
    setRetry(request);
    try {
      const result = await resultOf(token, '/api/work', request, controller.signal);
      if (controller.signal.aborted) return;
      const runId = result && matchesScope(result.scope, request.scope) && researchReceipt(result, request);
      if (!runId) throw new ApiError('unavailable');
      setRetry(null);
      setLookup({ input: runId, hidden: false });
      setNotice({ kind: 'status', text: '受け付けました。受付 ID で状態を確認できます。' });
    } catch (error) {
      if (controller.signal.aborted) return;
      if (!(error instanceof ApiError) || error.code === 'unavailable') {
        setNotice({ kind: 'error', text: '受付を確認できませんでした。同じ条件で再試行できます。' });
        return;
      }
      if (!retry || error.code !== 'denied') setRetry(null);
      if (error.code === 'denied') {
        denied('request');
      } else {
        setNotice({ kind: 'error', text: error.code === 'conflict'
          ? '受付を確認できませんでした。受付 ID が分かる場合は状態を確認してください。'
          : '受け付けられませんでした。比較条件と期間を確認してください。' });
      }
    } finally {
      finish(controller);
    }
  }

  async function read(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (active.current || frozen) return;
    const runId = researchId(lookup.input);
    if (!runId) {
      setNotice({ kind: 'error', text: '受付 ID を UUID 形式で入力してください。' });
      return;
    }
    const controller = begin('read');
    if (!controller) return;
    try {
      const result = await resultOf(token, '/api/research',
        { operation: 'read_research', scope: work.scope, run_id: runId }, controller.signal);
      if (controller.signal.aborted) return;
      const confirmed = result && matchesScope(result.scope, work.scope) && researchStatus(result, runId);
      if (!confirmed) throw new ApiError('unavailable');
      setLookup({ input: runId, hidden: false });
      setStatus(confirmed);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.code === 'denied') denied('read');
      else setNotice({ kind: 'error', text: '状態を確認できませんでした。受付 ID を確認して再試行してください。' });
    } finally {
      finish(controller);
    }
  }

  return <section className="panel research-desk" aria-labelledby={id + '-heading'}>
    <div className="panel-heading">
      <div>
        <h2 id={id + '-heading'}>追加調査</h2>
        <p>営業の追加調査を有効にしたデモ専用です。受付時の候補と出典の版をローカルで確認します。外部収集や AI は使いません。</p>
      </div>
    </div>
    <div className="research-request">
      <div className="research-conditions">
        <p><strong>対象</strong> {conditions.target.region} ・ {conditions.target.industry}</p>
        <p><strong>期間</strong> {periodLabel(conditions.period)}</p>
      </div>
      {retry && <button type="button" className="button primary" disabled={frozen || !!busy}
        onClick={() => void submit()}>{busy === 'request' ? '受付中…' : '同じ依頼を再試行'}</button>}
      {!busy && <button type="button" className="button secondary" disabled={frozen}
        aria-expanded={!!confirming} onClick={() => setConfirming(confirming ? null : retry ? 'forget' : 'create')}>
        {confirming ? '取り消す' : retry ? '再試行をやめる' : '追加調査を依頼'}
      </button>}
      {!frozen && confirming === 'create' && !retry && <div className="research-confirm">
        <p>受付時点の最新資料で、新しい受付を作成します。すでに依頼した調査の確認には下の受付 ID を使ってください。</p>
        <button type="button" className="button primary" onClick={() => void submit()}>新しい受付を作成</button>
      </div>}
      {!frozen && confirming === 'forget' && retry && <div className="research-confirm">
        <p>元の依頼が届いたかは不明です。この画面での再試行を終了しても、受け付け済みの調査は取り消されません。</p>
        <button type="button" className="button secondary" onClick={() => {
          setConfirming(null);
          setRetry(null);
          setNotice({ kind: 'status', text: '再試行を終了しました。新しい依頼はまだ送っていません。' });
        }}>この画面での再試行を終了</button>
      </div>}
    </div>
    <form className="research-lookup" onSubmit={read}>
      <label>
        <span>受付 ID</span>
        <input value={frozen || lookup.hidden ? '' : lookup.input} disabled={frozen} readOnly={!!busy} autoComplete="off"
          spellCheck={false} autoCapitalize="none" aria-describedby={id + '-hint'}
          onChange={event => { setConfirming(null); setLookup({ input: event.target.value, hidden: false }); setStatus(null); setNotice(null); }} />
      </label>
      <button type="submit" className="button secondary" disabled={frozen} aria-disabled={!!busy}>
        {busy === 'read' ? '確認中…' : !frozen && lookup.hidden ? '直前の ID で状態を確認' : '状態を確認'}
      </button>
      <p id={id + '-hint'}>
        {!frozen && lookup.hidden
          ? '直前の ID を再照会できます。別の ID を入力すると置き換わります。'
          : 'この画面を開き直したときは、控えた ID で確認できます。'}
      </p>
    </form>
    <div className="research-status" role="status">
      {!frozen && notice?.kind === 'status' && <p>{notice.text}</p>}
      {!frozen && status && <>
        <p><strong>{labels[status.state]}</strong></p>
        {status.state === 'done' && <p>受付時の候補 {status.candidate_count} 件 ・ 出典版 {status.source_count} 件</p>}
      </>}
    </div>
    <div className="research-error" role="alert">
      {!frozen && notice && notice.kind !== 'status' && <p>{notice.text}</p>}
    </div>
  </section>;
}

import { useLayoutEffect, useRef, useState } from 'react';
import { ApiError } from './api.ts';
import { isId, type Scope } from './contract.ts';
import { useReadFailure } from './read-access.ts';
import {
  condition, selection, selectionDetail, selectionPage,
  type Detail, type Member, type Repeatable, type SelectionRead, type SelectionWrite,
} from './selection.ts';
import { Shell } from './workspace.tsx';
import './selection.css';

type Display =
  | { kind: 'idle' | 'writing' | 'reading' | 'error'; message: string }
  | { kind: 'retry'; message: string; original: Repeatable }
  | { kind: 'list'; id: number; message: string; request: SelectionRead; rows: Member[] };

type Inspection =
  | { pending: true; row: Member | null }
  | { pending: false; row: Member; detail: Detail };

function Basis({ detail }: { detail: Detail }) {
  return <dl className="selection-basis" aria-label="候補の根拠">
    <dt>提案の根拠</dt><dd><bdi>{detail.proposal_basis}</bdi></dd>
    <dt>未確認事項</dt><dd><bdi>{detail.unverified.length ? detail.unverified.join('\n') : '記録なし'}</bdi></dd>
    <dt>候補の確認日時</dt><dd><time dateTime={detail.checked_at}>{detail.checked_at}</time></dd>
    <dt>資料の取得日時</dt><dd><time dateTime={detail.acquired_at}>{detail.acquired_at}</time></dd>
  </dl>;
}

function Results({ request, rows, write, inspect }: {
  request: SelectionRead; rows: Member[]; write: (change: SelectionWrite) => void;
  inspect: (row: Member) => Promise<Detail | undefined>;
}) {
  const [checked, setChecked] = useState(new Set<string>());
  const [inspection, setInspection] = useState<Inspection>();
  const [query, setQuery] = useState('');
  const [allIndex, setAllIndex] = useState(0);
  const [reviewIndex, setReviewIndex] = useState<number | null>(null);
  const section = useRef<HTMLElement>(null);
  const switchView = useRef<HTMLButtonElement>(null);
  const removedAt = useRef<number | null>(null);
  const reviewing = reviewIndex !== null;
  const { index, visible, first, last, pages, matched, selected, outside } =
    selectionPage(rows, reviewIndex ?? allIndex, checked, reviewing, query);
  const latest = request.operation === 'selection_members';

  // 解除した行と一緒にフォーカスが失われるため、次の行か全件に戻るボタンに移す。
  useLayoutEffect(() => {
    if (removedAt.current === null) return;
    const boxes = section.current?.querySelectorAll<HTMLInputElement>('input[type="checkbox"]');
    (boxes?.[removedAt.current] ?? switchView.current)?.focus();
    removedAt.current = null;
  }, [checked]);

  // 表示を切り替えても照会の終了までは二重に開かず、失敗した一覧で完了させない。
  function hideBasis() {
    setInspection(current => current?.pending ? { pending: true, row: null } : undefined);
  }

  async function toggleBasis(row: Member) {
    if (inspection?.pending) return;
    if (inspection?.row === row) return hideBasis();
    setInspection({ pending: true, row });
    const detail = await inspect(row);
    if (detail) {
      setInspection(current => current?.row === row ? { pending: false, row, detail } : undefined);
    }
  }

  function move(next: number) {
    hideBasis();
    if (reviewing) setReviewIndex(next);
    else setAllIndex(next);
    section.current?.scrollIntoView({ block: 'start' });
  }

  function changeQuery(value: string) {
    hideBasis();
    setQuery(value);
    setAllIndex(0);
    if (reviewing) setReviewIndex(0);
  }

  function toggle(id: string, position: number) {
    hideBasis();
    if (reviewing) removedAt.current = position;
    setChecked(previous => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  return <section className="panel selection-results" aria-labelledby="selection-heading" ref={section}>
    <div className="selection-summary">
      <div>
        <h2 id="selection-heading">{reviewing ? '選択中の候補' : latest ? '最新の候補' : '固定した候補の未完了分'}</h2>
        <p aria-live="polite">{latest ? `全${rows.length}件 · 全ページで選択${selected.length}件` : `現在確認できる対象 ${rows.length}件`}</p>
        <p aria-live="polite">該当{matched}件</p>
      </div>
      {latest && rows.length > 0 && <div className="selection-actions">
        <button ref={switchView} className="button secondary" onClick={() => {
          hideBasis();
          setReviewIndex(reviewing ? null : 0);
          section.current?.scrollIntoView({ block: 'start' });
        }}>{reviewing ? '全件に戻る' : '選択中のみ'}</button>
        <button className="button primary" disabled={!selected.length || outside > 0}
          onClick={() => write({ operation: 'freeze_selection', view_id: request.view_id,
            batch_id: crypto.randomUUID(), candidate_ids: selected })}>選んだ候補を固定する</button>
      </div>}
      {rows.length > 0 && <label className="selection-search">会社名・候補 ID・出典 ID で絞り込む
        <input type="search" autoComplete="off" spellCheck={false} value={query}
          onChange={event => changeQuery(event.target.value)} />
      </label>}
      {latest && outside > 0 && <div className="selection-hidden">
        <p role="status">絞り込みの外に選択中の候補が{outside}件あります。</p>
        <button className="button secondary" onClick={() => {
          changeQuery('');
          setReviewIndex(0);
          switchView.current?.focus();
          section.current?.scrollIntoView({ block: 'start' });
        }}>絞り込みを解除して全選択を確認</button>
      </div>}
      {pages > 0 && <nav className="selection-pages" aria-label="候補のページ">
        {pages > 1 && <button className="button secondary" disabled={index === 0}
          onClick={() => move(index - 1)}>前のページ</button>}
        <span aria-live="polite" aria-atomic="true">
          {reviewing && '選択中 · '}{index + 1} / {pages} ページ · {first}〜{last}件目（{visible.length}件）
        </span>
        {pages > 1 && <button className="button secondary" disabled={index + 1 === pages}
          onClick={() => move(index + 1)}>次のページ</button>}
      </nav>}
      {inspection?.pending && <span role="status">根拠を読み込んでいます…</span>}
    </div>
    {!rows.length && <p>現在表示できる候補がありません。ID と利用許可を確認してください。</p>}
    {reviewing && !selected.length && <p>選択中の候補はありません。「全件に戻る」で選び直せます。</p>}
    {rows.length > 0 && (!reviewing || selected.length > 0) && !matched && <p>絞り込みに該当する候補がありません。</p>}
    <ul>{visible.map((row, position) => <li key={row.candidate_id}>
      <div>
        {latest
          ? <label><input type="checkbox" checked={checked.has(row.candidate_id)} onChange={() => toggle(row.candidate_id, position)}
              aria-describedby={row.candidate_id} /><bdi>{row.display_name}</bdi></label>
          : <h3><bdi>{row.display_name}</bdi></h3>}
        <dl id={row.candidate_id}>
          <dt>候補 ID</dt><dd>{row.candidate_id}</dd>
          <dt>出典 ID</dt><dd>{row.source_id} · 第{row.source_revision}版</dd>
          <dt>実行 ID</dt><dd>{row.run_id}</dd>
        </dl>
      </div>
      <div className="selection-row-actions">
        <button className="button secondary" aria-describedby={row.candidate_id} aria-disabled={inspection?.pending}
          aria-expanded={inspection?.row === row && !inspection.pending} onClick={() => void toggleBasis(row)}>
          {inspection?.row === row && !inspection.pending ? '根拠を閉じる' : '根拠を見る'}
        </button>
        {!latest && <button className="button secondary" aria-describedby={row.candidate_id} disabled={inspection?.pending}
          onClick={() => write({ operation: 'finish_selection', batch_id: request.batch_id,
            candidate_id: row.candidate_id })}>確認を完了する</button>}
      </div>
      {inspection?.row === row && !inspection.pending && <Basis detail={inspection.detail} />}
    </li>)}</ul>
  </section>;
}

export function SelectionDesk({ token, scope }: { token: string; scope: Scope }) {
  const [region, setRegion] = useState('');
  const [industry, setIndustry] = useState('');
  const [view, setView] = useState('');
  const [batch, setBatch] = useState('');
  const [display, setDisplay] = useState<Display>({ kind: 'idle', message: '' });
  const locked = display.kind === 'writing' || display.kind === 'retry';
  const failRead = useReadFailure();
  const generation = useRef(0);
  const [session] = useState(() => new AbortController());
  useLayoutEffect(() => () => session.abort(), [session]);

  function clear() {
    generation.current++;
    setDisplay({ kind: 'idle', message: '' });
  }

  async function read(request: SelectionRead, message = '') {
    const id = ++generation.current;
    setDisplay({ kind: 'reading', message: message + '一覧を確認しています…' });
    try {
      const rows = await selection(token, scope, request, session.signal);
      if (id !== generation.current || session.signal.aborted || !rows) return;
      setDisplay({ kind: 'list', id, request, rows, message });
    } catch (error) {
      if (session.signal.aborted) return;
      // 入力前の応答でも、両方の許可を必要とするこの画面で拒否は有効。
      failRead(error);
      if (id === generation.current && !session.signal.aborted) {
        setDisplay({ kind: 'error', message: message + '一覧を確認できません。ID を確認して読み直してください。' });
      }
    }
  }

  async function inspect(row: Member) {
    if (display.kind !== 'list') return;
    try {
      const detail = await selectionDetail(token, scope, display.request, row, session.signal);
      if (display.id === generation.current && !session.signal.aborted) return detail;
    } catch (error) {
      if (session.signal.aborted) return;
      failRead(error);
      if (display.id === generation.current && !session.signal.aborted) {
        setDisplay({ kind: 'error', message: '根拠を確認できません。一覧を読み直してください。' });
      }
    }
  }

  async function write(request: SelectionWrite) {
    if (display.kind === 'writing' || (display.kind === 'retry' && display.original !== request)) return;
    generation.current++;
    if (request.operation === 'save_selection') setView(request.view_id);
    if (request.operation === 'freeze_selection') setBatch(request.batch_id);
    setDisplay({ kind: 'writing', message: '記録しています…' });
    try {
      await selection(token, scope, request, session.signal);
      if (session.signal.aborted) return;
    } catch (error) {
      if (session.signal.aborted) return;
      if (error instanceof ApiError && error.code === 'denied') return failRead(error);
      if (!(error instanceof ApiError) || error.code === 'unavailable') {
        if (request.operation === 'finish_selection') {
          return read({ operation: 'pending_selection', batch_id: request.batch_id },
            '完了操作の結果は不明です。再送せず、未完了分を照会します。');
        }
        setDisplay({ kind: 'retry', original: request, message: '記録の結果は不明です。同じ ID と内容で再試行できます。' });
        return;
      }
      setDisplay({ kind: 'error', message: '記録できませんでした。条件と ID を確認して一覧を読み直してください。' });
      return;
    }
    if (request.operation === 'save_selection') {
      setRegion('');
      setIndustry('');
      return read({ operation: 'selection_members', view_id: request.view_id }, '条件を保存しました。');
    }
    return read({ operation: 'pending_selection', batch_id: request.batch_id },
      request.operation === 'freeze_selection' ? '選んだ候補を固定しました。' : '1件の確認を完了しました。');
  }

  return <Shell title="営業先の確認">
    <header className="hero"><div>
      <span className="hero-stream" aria-hidden="true" />
      <h1>営業候補の手動確認</h1>
      <p>最新の一覧から候補を選び、当時の出典で確認を続けます。追加調査や連絡は行いません。</p>
      <div className="hero-period"><span>仕事 ID　{scope.work_id}</span></div>
    </div></header>
    <div className="selection-desk">
      <div className="selection-controls">
        <form className="panel" autoComplete="off" onSubmit={event => {
          event.preventDefault();
          if (!locked && condition(region) && condition(industry)) {
            void write({ operation: 'save_selection', view_id: crypto.randomUUID(), region, industry });
          }
        }}>
          <h2>新しい条件を保存</h2>
          <p>地域と業種は各256文字まで。空白も含めて完全一致で探します。</p>
          <div className="selection-fields">
            <label>地域<input required value={region} readOnly={locked} placeholder="架空市"
              onChange={event => { clear(); setRegion(event.target.value); }} /></label>
            <label>業種<input required value={industry} readOnly={locked} placeholder="架空業種"
              onChange={event => { clear(); setIndustry(event.target.value); }} /></label>
          </div>
          <button className="button primary" disabled={locked || !condition(region) || !condition(industry)}>条件を保存して開く</button>
        </form>
        <section className="panel" aria-labelledby="resume-heading">
          <h2 id="resume-heading">保存した ID から開く</h2>
          <p>別のタブで続けるときは、必要な ID を控えて入力してください。</p>
          <div className="selection-fields">
            <label>条件 ID<input value={view} readOnly={locked} autoComplete="off" spellCheck={false}
              onChange={event => { clear(); setView(event.target.value); }} /></label>
            <button className="button secondary" disabled={locked || !isId(view)}
              onClick={() => void read({ operation: 'selection_members', view_id: view })}>最新の候補を開く</button>
          </div>
          <div className="selection-fields">
            <label>一括 ID<input value={batch} readOnly={locked} autoComplete="off" spellCheck={false}
              onChange={event => { clear(); setBatch(event.target.value); }} /></label>
            <button className="button secondary" disabled={locked || !isId(batch)}
              onClick={() => void read({ operation: 'pending_selection', batch_id: batch })}>未完了分を開く</button>
          </div>
        </section>
      </div>
      <div role={display.kind === 'error' || display.kind === 'retry' ? 'alert' : 'status'}>
        {display.message}
        {display.kind === 'retry' && <>
          <button className="button primary" onClick={() => void write(display.original)}>同じ内容で再試行</button>
          <button className="button secondary" onClick={clear}>再試行をやめる</button>
        </>}
      </div>
      {display.kind === 'list' && <Results key={display.id} request={display.request} rows={display.rows}
        write={write} inspect={inspect} />}
    </div>
  </Shell>;
}

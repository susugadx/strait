import { useState } from 'react';
import { CandidateDownload } from './candidate-download.tsx';
import { ResearchDesk } from './research-desk.tsx';
import type { ReactNode } from 'react';
import { useSubmission, type Connection } from './submission.tsx';
import type { ComparisonTarget, ContactEvent, Version, Work } from './contract.ts';
import { SalesPanel } from './manuscript-panel.tsx';
import { DraftEditor, type Editing } from './editor.tsx';
import { comparisonCandidates, date, displayId, draftLabel, isLatest, periodLabel, sameVersion } from './model.ts';

type Selection = { candidateId: string } | Version;

export function Shell({ children, onNavigate, title = '営業デスク', firstLink = '候補の比較' }: {
  title?: string;
  firstLink?: string;
  children: ReactNode;
  onNavigate?: (target: string) => void;
}) {
  const [section, setSection] = useState('comparison');
  function navigate(target: string) {
    setSection(target);
    onNavigate?.(target);
  }
  return <div className="shell">
    <aside className="rail" aria-label={title}>
      <div className="wordmark">
        <span className="strait-mark" aria-hidden="true"><i /><i /><i /></span>
        <span>Strait<span className="wordmark-subtitle">{title}</span></span>
      </div>
      {onNavigate && <nav className="rail-nav" aria-label="この画面の移動">
        <button type="button" aria-current={section === 'comparison' ? 'location' : undefined} onClick={() => navigate('comparison')}>
          <span className="nav-icon compare-icon" aria-hidden="true" />{firstLink}
        </button>
        <button type="button" aria-current={section === 'saved-drafts' ? 'location' : undefined} onClick={() => navigate('saved-drafts')}>
          <span className="nav-icon page-icon" aria-hidden="true" />保存済みの下書き
        </button>
      </nav>}
      <svg className="current-lines" aria-hidden="true" viewBox="0 0 216 176" fill="none">
        {Array.from({ length: 25 }, (_, i) => <path key={i}
          d={`M-12 ${67 + i * 3} C62 ${4 + i * 5}, 111 ${177 - i * 3}, 228 ${42 - i * 1.5}`}
          stroke={i % 6 === 0 ? '#b4f4ff' : '#63cbff'} strokeWidth={i % 6 === 0 ? 1 : 0.7} />)}
      </svg>
      <div className="rail-footer"><span aria-hidden="true" />架空データでの確認</div>
    </aside>
    <main className="workspace">{children}</main>
  </div>;
}

export function goToSection(target: string) {
  const section = document.getElementById(target);
  section?.scrollIntoView({ block: 'start' });
  section?.focus({ preventScroll: true });
}

export function Workspace({ work, contacts, researchDemo, ...connection }: Connection & {
  work: Work; contacts: ContactEvent[]; researchDemo: boolean;
}) {
  const { activity } = connection;
  const [offerStopped, setOfferStopped] = useState(false);
  const [overrides, setOverrides] = useState<Partial<ComparisonTarget>>({});
  const filter = { ...work.target, ...overrides };
  const [csvStopped, setCsvStopped] = useState(false);
  const [selection, setSelection] = useState<Selection | undefined>(() => {
    const stored = work.drafts.find((draft) => isLatest(draft, work.drafts));
    const first = comparisonCandidates(work.candidates, work.target)[0];
    return stored ?? (first && { candidateId: first.candidate_id });
  });
  // 仕事と接続が変わると Workspace ごと破棄。未確定の本文は永続キャッシュに書かない。
  const [edits, setEdits] = useState<Record<string, Editing>>({});
  const candidates = comparisonCandidates(work.candidates, filter);
  // 絞り込みで隠れただけの候補は通常の編集欄に戻せる。訂正で外れた場合は
  // 利用者が入力した部分だけを取り出し、別の候補へ自動で引き継がない。
  const editableKeys = new Set([
    ...work.candidates.filter((item) => item.in_comparison).map((item) => item.candidate_id),
    ...work.drafts.map((draft) => `${draft.artifact_id}/${draft.revision}`),
  ]);
  const detached = Object.entries(edits).filter(([key, fields]) =>
    !editableKeys.has(key) && (fields.proposal || fields.outreach || fields.note));
  const saved = selection && 'artifact_id' in selection
    ? work.drafts.find((draft) => sameVersion(draft, selection))
    : undefined;
  const candidateId = selection && 'candidateId' in selection ? selection.candidateId : saved?.draft.candidate_id;
  const candidate = work.candidates.find((item) => item.candidate_id === candidateId);
  const active = saved ? candidate : candidates.find((item) => item.candidate_id === candidateId);
  const editorKey = saved ? `${saved.artifact_id}/${saved.revision}` : active?.candidate_id ?? '';
  function editFields(fields: Editing) {
    setEdits(all => ({ ...all, [editorKey]: { ...all[editorKey], ...fields } }));
  }
  const { frozen, message, submit, refresh, clearNotice } = useSubmission(connection, version => {
    editFields({ proposal: undefined, outreach: undefined });
    setOfferStopped(false);
    setSelection(version);
  }, () => editFields({ note: undefined, chosen: undefined }));

  function choose(next: Selection) {
    setOfferStopped(false);
    setSelection(next);
    clearNotice();
    if (window.matchMedia('(max-width: 760px)').matches) goToSection('editor');
  }

  return <Shell onNavigate={activity ? undefined : goToSection}>
    {activity === 'refreshing' && <div className="state-panel" role="status">最新の情報を読み込んでいます…</div>}
    {activity === 'unavailable' && <div className="state-panel" role="alert">
      <h1>最新の情報を読み込めませんでした</h1>
      <button className="button primary" onClick={() => void refresh()}>もう一度読み込む</button>
    </div>}
    <div hidden={!!activity}>
      <header className="hero">
        <div className="hero-stream" aria-hidden="true" />
        <div className="hero-content">
          <h1>営業先の比較</h1>
          <p>公開情報を見比べて、提案と初回連絡文を作成します。</p>
          <div className="hero-period">
            <span className="calendar-icon" aria-hidden="true" />
            比較期間 <span>{periodLabel(work.period)}</span>
          </div>
        </div>
        <button type="button" id="refresh" className="button refresh" disabled={frozen} onClick={() => void refresh()}>
          <span aria-hidden="true">↻</span> 最新を読み込む
        </button>
      </header>

      <div className="desk-grid">
        <div className="comparison-column">
          <section id="comparison" className="panel panel-comparison" tabIndex={-1} aria-labelledby="comparison-heading">
            <div className="panel-heading">
              <div><h2 id="comparison-heading">候補の比較</h2><p>提案の根拠と未確認点を見比べる</p></div>
              <span className="pill count" aria-live="polite">{candidates.length} 件</span>
            </div>
            <fieldset className="filters" disabled={frozen}>
              <label>地域<input aria-label="地域" name="region" value={filter.region} onChange={(event) => setOverrides({ ...overrides, region: event.target.value })} /></label>
              <label>業種<input aria-label="業種" name="industry" value={filter.industry} onChange={(event) => setOverrides({ ...overrides, industry: event.target.value })} /></label>
              {Object.keys(overrides).length > 0 &&
                <button type="button" className="button secondary" onClick={() => setOverrides({})}>比較条件に戻す</button>}
            </fieldset>
            <div className="candidate-list" data-testid="candidate-list">
              {candidates.map((item, index) => {
                const selected = active?.candidate_id === item.candidate_id && !saved;
                const sameName = candidates.filter((other) => other.name === item.name).length > 1;
                return <button type="button" className="candidate-card" key={item.candidate_id}
                  data-testid="candidate-option" data-candidate-id={item.candidate_id}
                  aria-pressed={selected} disabled={frozen} onClick={() => choose({ candidateId: item.candidate_id })}>
                  <span className="candidate-heading">
                    <span className={`candidate-icon tone-${index % 2}`} aria-hidden="true"><i /></span>
                    <span className="candidate-name">
                      <strong>{item.name}</strong>
                      <span>{[item.region, item.industry].filter(Boolean).join(' ・ ') || '地域・業種は未確認'}
                        {sameName && ` ・ ID ${displayId(item.candidate_id, work.candidates.map((c) => c.candidate_id))}`}
                      </span>
                    </span>
                    <span className="candidate-arrow" aria-hidden="true">›</span>
                  </span>
                  <span className="candidate-basis"><span>提案理由</span>{item.proposal_basis}</span>
                  <span className="candidate-facts">
                    <span>確認日 <time dateTime={item.checked_at}>{date(item.checked_at)}</time></span>
                    <span>出典 {item.evidence.length} 件</span>
                    <span>未確認 {item.unverified.length} 件</span>
                  </span>
                </button>;
              })}
              {candidates.length === 0 && <p className="empty">この条件に一致する候補はありません。</p>}
            </div>
            {csvStopped && <p role="alert" className="notice error" data-testid="candidate-stopped">
              閲覧許可または候補の情報を確認できなかったため、CSVの保存を中止しました。最新の表示を確認してください。
            </p>}
            {!frozen && candidates.length > 0 && <CandidateDownload key={JSON.stringify([editorKey, filter.region, filter.industry])}
              work={work} filter={filter} token={connection.token} onCheck={() => setCsvStopped(false)}
              onMismatch={async () => { setCsvStopped(true); await refresh(); }} />}
          </section>

          {researchDemo && <ResearchDesk work={work} token={connection.token} frozen={frozen} onDenied={() => void refresh()} />}
          <section id="saved-drafts" className="panel saved-panel" tabIndex={-1} aria-labelledby="saved-heading">
            <div className="panel-heading">
              <h2 id="saved-heading">保存済みの下書き</h2>
              <span className="pill count">{work.drafts.length} 版</span>
            </div>
            {work.drafts.length ? <ul className="saved-list">
              {work.drafts.map((draft) => {
                const owner = work.candidates.find((item) => item.candidate_id === draft.draft.candidate_id);
                const current = isLatest(draft, work.drafts);
                return <li key={`${draft.artifact_id}/${draft.revision}`}>
                  <button type="button" disabled={frozen} data-testid="saved-draft" data-artifact-id={draft.artifact_id}
                    data-revision={draft.revision} aria-pressed={!!saved && sameVersion(saved, draft)} onClick={() => choose(draft)}>
                    <span className="nav-icon page-icon" aria-hidden="true" />
                    <span>
                      <strong>{owner?.name} · {draftLabel(draft, work.drafts)}</strong>
                      <small className="draft-preview">{Array.from(draft.draft.proposal).slice(0, 36).join('')}</small>
                      <small>{owner?.in_comparison ? '比較中の候補' : '保存時の候補'} · {current ? '最新の保存版' : '以前の保存版'}</small>
                    </span>
                    <span className="pill">第 {draft.revision} 版</span>
                  </button>
                </li>;
              })}
            </ul> : <p className="empty">下書きを保存すると、ここから開き直せます。</p>}
            {detached.length > 0 && <section aria-label="比較から外れた候補の入力">
              <h3>訂正前の未保存の入力</h3>
              <p className="archived">相手と出典を確認し、必要な部分をコピーしてください。画面を閉じると消えます。</p>
              {detached.map(([key, fields]) => <details key={key} className="draft-form" data-testid="detached">
                <summary className="evidence-meta">訂正前の ID {key}</summary>
                {fields.proposal && <label>提案<textarea readOnly value={fields.proposal} /></label>}
                {fields.outreach && <label>初回連絡文<textarea readOnly value={fields.outreach} /></label>}
                {fields.note && <label>メモ<textarea readOnly value={fields.note} /></label>}
              </details>)}
            </section>}
          </section>
        </div>

        <section id="editor" className="panel editor-panel" tabIndex={-1} aria-labelledby="editor-heading">
          <div className="editor-heading">
            <span className="editor-icon" aria-hidden="true">↗</span>
            <div><h2 id="editor-heading">提案の下書き</h2><p>{active?.name ?? '比較一覧から候補を選択'}
              {saved && ` · ${draftLabel(saved, work.drafts)}`}</p></div>
            {active && <span className="pill"><span className="status-dot" aria-hidden="true" />
              {saved ? `保存済み · 第 ${saved.revision} 版` : '新規'}
            </span>}
          </div>
          {message}
          {active ? <DraftEditor
            key={editorKey} values={edits[editorKey] ?? {}} change={editFields}
            candidate={active} saved={saved} work={work} contacts={contacts}
            disabled={frozen} submit={submit}
          /> : <p className="empty editor-empty">候補を選ぶと、根拠の確認と下書きの編集ができます。</p>}
        </section>
        {offerStopped && <p className="notice error" role="alert" data-testid="offer-stopped">
          閲覧許可または保存版の一致を確認できなかったため、提案・連絡文の出力を中止しました。宛先と版を確認してからやり直してください。
        </p>}
        {!frozen && saved && active && <SalesPanel key={editorKey} token={connection.token}
          work={work} saved={saved} frozen={frozen}
          onCheck={() => { setOfferStopped(false); clearNotice(); }}
          onMismatch={async () => { setOfferStopped(true); await refresh(); }} />}
      </div>
    </div>
  </Shell>;
}

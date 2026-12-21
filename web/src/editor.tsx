import { useState } from 'react';
import type { FormEvent } from 'react';
import type { Candidate, Change, ContactEvent, ContactKind, Evidence, SavedDraft, Work } from './contract.ts';
import { contactActions, contactLabels, date, displayId, draftContent, draftLabel, isLatest, nextContact, periodLabel, sameVersion, validText } from './model.ts';

export type Editing = { proposal?: string; outreach?: string; note?: string; chosen?: ContactKind };
type FormState = { values: Editing; change: (fields: Editing) => void };

export function DraftEditor({ candidate, saved, work, contacts, values, change, disabled, submit }: FormState & {
  candidate: Candidate;
  saved: SavedDraft | undefined;
  work: Work;
  contacts: ContactEvent[];
  disabled: boolean;
  submit: (change: Change) => Promise<void>;
}) {
  const proposal = values.proposal ?? saved?.draft.proposal ?? '';
  const outreach = values.outreach ?? saved?.draft.outreach ?? '';
  const [validation, setValidation] = useState(false);
  const citedMetrics = !!saved?.draft.outcome_versions.length;
  const canEdit = !saved || (isLatest(saved, work.drafts) && !citedMetrics);

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canEdit || disabled) return;
    if (!validText(proposal) || !validText(outreach)) {
      setValidation(true);
      return;
    }
    setValidation(false);
    void submit({
      operation: 'save_draft',
      scope: work.scope,
      request_id: crypto.randomUUID(),
      target: saved ? { mode: 'revise', artifact_id: saved.artifact_id, revision: saved.revision } : { mode: 'create' },
      draft: draftContent(candidate, saved, proposal, outreach),
    });
  }

  return <div className="editor-body">
    {!candidate.in_comparison && <p className="archived" data-testid="archived-candidate">保存時の候補 · 現在の比較対象からは外れています</p>}
    <div className="basis-card">
      <span className="field-caption">提案理由</span>
      <p>{candidate.proposal_basis}</p>
      <div className="basis-meta">
        <span>確認日 <time dateTime={candidate.checked_at}>{date(candidate.checked_at)}</time></span>
        <span className="identifier">候補 ID {displayId(candidate.candidate_id, work.candidates.map((c) => c.candidate_id))}</span>
      </div>
    </div>
    <form className="draft-form" onSubmit={save} autoComplete="off">
      {citedMetrics && <p className="archived">観測値を引用した保存版を表示しています。</p>}
      {!canEdit && !citedMetrics && <p className="archived">以前の保存版を表示しています。</p>}
      <label htmlFor="proposal">提案</label>
      <textarea id="proposal" name="proposal" rows={3} value={canEdit ? proposal : saved?.draft.proposal}
        placeholder="相手の状況に合わせた提案を書く" readOnly={!canEdit} disabled={disabled}
        aria-invalid={validation && !validText(proposal)} onChange={(event) => change({ proposal: event.target.value })} />
      <label htmlFor="outreach">初回連絡文</label>
      <textarea id="outreach" name="outreach" rows={3} value={canEdit ? outreach : saved?.draft.outreach}
        placeholder="相手に伝える最初の一文を書く" readOnly={!canEdit} disabled={disabled}
        aria-invalid={validation && !validText(outreach)} onChange={(event) => change({ outreach: event.target.value })} />
      {validation && <p className="validation" role="alert">提案と初回連絡文を入力してください。</p>}
      {canEdit && <button className="button primary save" data-testid="save-draft" type="submit" disabled={disabled}>
        <span className="nav-icon page-icon" aria-hidden="true" />{saved ? '改訂版を保存する' : '送信せずに保存する'}
      </button>}
    </form>
    {saved && !canEdit && (proposal !== saved.draft.proposal || outreach !== saved.draft.outreach) &&
      <section className="draft-form" aria-label="未保存の入力">
        <p className="archived">第 {saved.revision} 版で編集中の内容です。必要な部分をコピーして最新版に反映してください。</p>
        <label htmlFor="local-proposal">未保存の提案</label>
        <textarea id="local-proposal" readOnly rows={3} value={proposal} />
        <label htmlFor="local-outreach">未保存の初回連絡文</label>
        <textarea id="local-outreach" readOnly rows={3} value={outreach} />
      </section>}
    <section className="evidence-section" aria-labelledby="evidence-heading">
      <h3 id="evidence-heading">{saved ? '保存時に引用した出典' : '根拠と未確認点'}</h3>
      <EvidenceList items={saved ? saved.cited_sources : candidate.evidence} />
      <div className="unverified">
        <span className="field-caption">未確認点</span>
        {candidate.unverified.length ? <ul>{candidate.unverified.map((item, index) => <li key={index}>{item}</li>)}</ul> : <p>登録されていません。</p>}
      </div>
    </section>
    {saved && <ContactForm values={values} change={change} work={work} saved={saved} events={contacts.filter((item) => sameVersion(item, saved))}
      disabled={disabled} submit={submit} />}
  </div>;
}

export function EvidenceList({ items, notes, periods }: { items: Evidence[]; notes?: string[]; periods?: string[] }) {
  return items.length ? <ul className="evidence-list">
    {items.map(({ source, locator, acquired_at, published_at, period, usage_terms }, index) =>
      <li key={`${source.source_id}/${source.revision}`} data-testid="evidence"
        data-source-id={source.source_id} data-revision={source.revision}>
        <div className="evidence-top"><span className="evidence-locator">{periods?.[index]}{locator}</span><span className="pill">第 {source.revision} 版</span></div>
        {notes && <p className="sheet-note">{notes[index]}</p>}
        <div className="evidence-meta">出典 ID {source.source_id}</div>
        <div className="evidence-meta">取得 <time dateTime={acquired_at}>{acquired_at.replace('T', ' ')}</time> · {usage_terms}</div>
        {published_at && <div className="evidence-meta">公開 <time dateTime={published_at}>{published_at.replace('T', ' ')}</time></div>}
        {period && <div className="evidence-meta">資料の期間 {periodLabel(period)}</div>}
      </li>)}
  </ul> : <p className="empty">紐づく出典はありません。</p>;
}

function ContactForm({ work, saved, events, values, change, disabled, submit }: FormState & {
  work: Work;
  saved: SavedDraft;
  events: ContactEvent[];
  disabled: boolean;
  submit: (change: Change) => Promise<void>;
}) {
  const { note = '', chosen } = values;
  const tooLong = Array.from(note).length > 2000;
  const latest = events.at(-1)?.kind;
  const choices = nextContact(latest);
  const kind = chosen && choices.includes(chosen) ? chosen : choices[0];

  function record(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!kind || disabled || tooLong) return;
    void submit({
      operation: 'record_contact',
      scope: work.scope,
      request_id: crypto.randomUUID(),
      artifact_id: saved.artifact_id,
      revision: saved.revision,
      kind,
      note,
    });
  }

  return <section className="contact-section" aria-labelledby="contact-heading">
    <div className="contact-heading">
      <h3 id="contact-heading">接触結果</h3>
      <span className="pill" data-testid="contact-status">{latest ? contactLabels[latest] : '未送信'}</span>
    </div>
    <p>架空の手動接触を、{draftLabel(saved, work.drafts)} の第 {saved.revision} 版に記録します。</p>
    {kind && <form onSubmit={record} autoComplete="off">
      <label>記録する結果
        <select name="contact-kind" disabled={disabled} value={kind} onChange={(event) => change({ chosen: event.target.value as ContactKind })}>
          {choices.map((choice) => <option key={choice} value={choice}>{contactActions[choice]}</option>)}
        </select>
      </label>
      <label>メモ（任意）
        <textarea name="contact-note" rows={2} aria-invalid={tooLong} disabled={disabled} value={note} onChange={(event) => change({ note: event.target.value })} />
      </label>
      {tooLong && <p className="validation" role="alert">メモは2,000文字以内で入力してください。</p>}
      <button className="button secondary" type="submit" data-testid="record-contact" disabled={disabled || tooLong}>結果を記録する</button>
    </form>}
    {!kind && note && <label>未保存のメモ<textarea readOnly rows={2} value={note} /></label>}
    {events.length > 0 && <ol className="contact-events">
      {events.map((event, index) =>
        <li key={index}><time dateTime={event.recorded_at}>{date(event.recorded_at)}</time>
          <strong>{contactLabels[event.kind]}</strong>{event.note && <p>{event.note}</p>}</li>)}
    </ol>}
  </section>;
}

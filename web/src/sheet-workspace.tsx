import { Fragment, useEffect, useState, type FormEvent } from 'react';
import { reviewTime } from './actions.ts';
import { ManuscriptPanel } from './manuscript-panel.tsx';
import { ReportCheckPanel } from './report-check-panel.tsx';
import { ReportExport } from './report-export.tsx';
import { ReportPreview } from './report-preview.tsx';
import { useOutcomeEditor } from './outcome-desk.tsx';
import { ActionDesk, ActionSummary, useActionEditor } from './action-desk.tsx';
import { draftLabel, isLatest, sameVersion, validText } from './model.ts';
import { ReferenceDetails } from './references.tsx';
import { UnitDownload } from './unit-download.tsx';
import {
  buildDraft, editorKey, fields, fieldText, kindOf, kinds, memoKey, resolveSheet, sameSources, selectMemos, sourceRefs, versionRef,
  type Edit, type Field, type Kind, type References, type Selection, type SheetWork,
} from './sheet.ts';
import { useSubmission, type Connection } from './submission.tsx';
import { goToSection, Shell } from './workspace.tsx';
import { FileReportPanel, type FileReportSelection } from './file-report-panel.tsx';

const labels = {
  theme: 'テーマ', rationale: 'テーマの選定理由', demand_hypothesis: '需要の仮説', headline: '見出し',
  metric: '確認予定の指標', uncertainties: '未確定事項', next_steps: '次の確認事項',
};
const bodyLabels = { article: '記事本文', social: '投稿本文', site: '修正内容', report: '報告文' };

function label(kind: Kind, field: Field) {
  return field === 'body' ? bodyLabels[kind] : labels[field];
}

// 一覧と選択中の履歴で同じ時刻を使う。表示の更新にサーバーへの再照会は不要。
function useReviewTime(work: SheetWork) {
  const [tick, refresh] = useState(0);
  const now = Date.now();
  let hasDeadline = false;
  let next = Infinity;
  for (const draft of work.drafts) {
    for (const history of draft.actions) {
      const due = reviewTime(history);
      if (!Number.isFinite(due)) continue;
      hasDeadline = true;
      if (due > now && due < next) next = due;
    }
  }
  useEffect(() => {
    // スリープや時計の変更中にはタイマーと現地時刻がずれることがある。
    const resume = () => {
      if (!document.hidden) refresh(tick => tick + 1);
    };
    document.addEventListener('visibilitychange', resume);
    window.addEventListener('focus', resume);
    return () => {
      document.removeEventListener('visibilitychange', resume);
      window.removeEventListener('focus', resume);
    };
  }, []);
  useEffect(() => {
    if (!hasDeadline || document.hidden) return;
    // 直近の期日を優先し、すべて到来済みでも時計の巻き戻しを確認する。
    const delay = Math.min(60_000, Math.max(0, next - Date.now()));
    const timer = window.setTimeout(() => refresh(value => value + 1), delay);
    return () => window.clearTimeout(timer);
  }, [hasDeadline, next, now, tick]);
  return now;
}

export function SheetWorkspace({ work, ...connection }: Connection & { work: SheetWork }) {
  const { activity } = connection;
  const acquisition = work.scope.purpose === 'acquisition';
  const current = work.latest;
  const waiting = current === null;
  const [selection, setSelection] = useState<Selection>(() => {
    if (waiting) return 'new';
    const first = work.drafts.find(item => isLatest(item, work.drafts));
    return first ? versionRef(first) : 'new';
  });
  const [edits, setEdits] = useState<Record<string, Edit | undefined>>({});
  const [validation, setValidation] = useState(false);
  // 照合に失敗した項目は再読込中に消える。中止の案内だけをこの仕事に残す。
  const [stopped, setStopped] = useState<string>();
  const clearStopped = () => setStopped(undefined);
  const key = editorKey(selection);
  const actionEditor = useActionEditor(key);
  const outcomeEditor = useOutcomeEditor(key);
  const now = useReviewTime(work);
  const edit = edits[key];
  const sheet = resolveSheet(work, selection, edit);
  const { saved, kind, article, original, available } = sheet;
  const archived = !!saved && !isLatest(saved, work.drafts);
  const latestReport = saved && kind === 'report'
    ? (archived ? work.drafts.find(item => item.artifact_id === saved.artifact_id && isLatest(item, work.drafts)) : saved)
    : undefined;
  const refs = archived ? original : sheet.references;
  const latest = !!refs && !!current && sameSources(sourceRefs(refs), current.evidence);
  const originalRefs = !!refs && !!original && sameSources(sourceRefs(refs), original.evidence);
  // 保留中でも保存時の根拠は読める。編集中の引用や保存の可否は変えない。
  const archivePreview = waiting && !refs && saved ? original : undefined;
  const displayed = refs ?? archivePreview;
  const viewingOriginal = originalRefs || !!archivePreview;
  const canOpenNew = !waiting || !!edits.new;
  // 照会条件だけを同じ仕事に保持する。再読がすぐ終わる場合も実績は再照会を求める。
  const [reportSelection, setReportSelection] = useState<FileReportSelection>({
    medium: 'search_console', specified: false, revisionInput: '',
  });
  const [readKey, setReadKey] = useState(0);
  function reload() {
    setReadKey(value => value + 1);
    return connection.reload();
  }

  const { frozen, message, actionNotice, submit, refresh, clearNotice } = useSubmission({ ...connection, reload }, version => {
    setEdits(all => ({ ...all, [key]: undefined }));
    actionEditor.close();
    outcomeEditor.close();
    setSelection(version);
    clearStopped();
    setValidation(false);
  }, operation => {
    if (operation === 'record_outcome') outcomeEditor.discard();
    else actionEditor.discard();
  }, work);

  function stopWithReload(operation: string) {
    setStopped(operation);
    return refresh();
  }

  function choose(next: Selection, focusEditor = false) {
    if (frozen || (!canOpenNew && next === 'new')) return;
    actionEditor.close();
    outcomeEditor.close();
    setSelection(next);
    clearStopped();
    setValidation(false);
    clearNotice();
    if (focusEditor || window.matchMedia('(max-width: 760px)').matches) goToSection('editor');
  }

  function update(text: Edit['text'], use?: References) {
    clearNotice();
    if (use) clearStopped();
    setEdits(all => {
      const previous = all[key];
      const selected = use ? sourceRefs(use) : previous?.refs ?? (refs && sourceRefs(refs));
      if (!selected) return all;
      return { ...all, [key]: { refs: selected, text: { ...previous?.text, ...text } } };
    });
  }

  const selected = refs ? sourceRefs(refs) : [];
  const canChoose = !archived && work.memos.length > 1 && !!selectMemos(work, selected);

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (frozen || archived || !refs) return;
    const draft = buildDraft(sheet, edit);
    if (!draft) {
      setValidation(true);
      return;
    }
    setValidation(false);
    void submit({
      operation: 'save_draft', scope: work.scope, request_id: crypto.randomUUID(),
      target: saved ? { mode: 'revise', ...versionRef(saved) } : { mode: 'create' }, draft,
    });
  }

  return <Shell title={acquisition ? '自社集客' : '顧客運用'} firstLink={acquisition ? '相談メモ' : '前後の比較'}
    onNavigate={activity ? undefined : goToSection}>
    {activity === 'refreshing' && <div className="state-panel" role="status">最新の情報を読み込んでいます…</div>}
    {activity === 'unavailable' && <div className="state-panel" role="alert">
      <h1>最新の情報を読み込めませんでした</h1>
      <button className="button primary" onClick={() => void refresh()}>もう一度読み込む</button>
    </div>}
    {!activity && <div className="sheet">
      <header className="hero">
        <div className="hero-stream" aria-hidden="true" />
        <div className="hero-content">
          <h1>{acquisition ? '自社集客の原稿' : '顧客向けの報告'}</h1>
          <p>{work.objective}</p>
          <div className="hero-period"><span className="nav-icon page-icon" aria-hidden="true" />
            手動で編集 · {acquisition ? '公開・送信はしません' : '顧客には送信しません'}
          </div>
        </div>
        <button type="button" id="refresh" className="button refresh" disabled={frozen} onClick={() => { clearStopped(); void refresh(); }}>
          <span aria-hidden="true">↻</span> 最新を読み込む
        </button>
      </header>

      {stopped && <p className="notice error" role="alert" data-testid="export-stopped">
        閲覧許可または資料の一致を確認できなかったため、{stopped}を中止しました。資料を確認してからやり直してください。
      </p>}
      {acquisition && <FileReportPanel key={readKey} token={connection.token}
        selection={reportSelection} onChange={setReportSelection}
        scope={{ ...work.scope, purpose: 'acquisition' }} onDenied={() => void reload()} />}
      <div className="desk-grid">
        <section id="comparison" className="panel panel-comparison" tabIndex={-1} aria-labelledby="comparison-heading">
          <div className="panel-heading">
            <div><h2 id="comparison-heading">{acquisition ? '相談メモ' : '前後の比較'}</h2>
              <p>{acquisition ? '選定の根拠と需要の仮説を分けて記録します。' : 'イベントと実際の受付件数を照合します。'}</p>
            </div>
            {displayed && <span className="pill">{viewingOriginal ? (saved ? '保存時の資料' : '元記事の資料') : latest ? '最新の資料' : '編集中の資料'}</span>}
          </div>
          {displayed && <ReferenceDetails refs={displayed} />}
          {displayed?.comparison && displayed.unit_cost && (latest || viewingOriginal) &&
            <UnitDownload key={JSON.stringify([work.scope, key, viewingOriginal, sourceRefs(displayed)])}
              work={work} version={viewingOriginal && saved ? versionRef(saved) : undefined}
              token={connection.token} frozen={frozen} onCheck={clearStopped}
              onMismatch={() => stopWithReload('単価CSVの保存')} />}
          {!available && <p className="archived">
            選んだ版の資料を確認できません。保存済みの一覧から選び直してください。
            {!waiting && '新規作成にも切り替えられます。'}
          </p>}
          {waiting && <p className="archived" role="status">
            資料の確認が済むまで、最新の比較を保留しています。保存時の資料は保存済みの下書きから確認できます。
          </p>}
          {!waiting && available && !refs && <p className="archived">編集中の資料を確認できません。最新の資料を選び、入力した内容を確認してください。</p>}
          {canChoose && <details className="memo-picker">
            <summary>引用するメモを選ぶ</summary>
            <p>選んだ順に引用します。最低1件は残してください。</p>
            {work.memos.map(({ evidence, content }) => {
              const { source } = evidence;
              const id = memoKey(source);
              const index = selected.findIndex(ref => memoKey(ref) === id);
              return <label key={id}>
                <input type="checkbox" checked={index >= 0} disabled={frozen || (index >= 0 && selected.length === 1)}
                  onChange={() => {
                    const next = index < 0 ? [...selected, source] : selected.filter((_, i) => i !== index);
                    const chosen = selectMemos(work, next);
                    if (chosen) update({}, chosen);
                  }} />
                <span>
                  <strong>{evidence.locator} · 第 {source.revision} 版{index >= 0 && `（引用順 ${index + 1}）`}</strong>
                  <span className="sheet-note">{content}</span>
                  <small>出典 ID {source.source_id} · 取得 {evidence.acquired_at}</small>
                </span>
              </label>;
            })}
          </details>}
          {current && available && !archived && !latest && <div className="reference-choice">
            <p>最新の資料に切り替えても入力中の文章は変わりません。</p>
            <button className="button secondary" data-testid="apply-latest" disabled={frozen} onClick={() => update({}, current)}>
              最新の資料を反映
            </button>
          </div>}
          {available && !archived && original && !originalRefs && <div className="reference-choice">
            <p>{waiting && !refs ? '保存時の資料を表示しています。編集中の引用は変更していません。' : '引用する資料を変更しました。保存前に本文を確認してください。'}</p>
            <button className="button secondary" disabled={frozen} onClick={() => update({}, original)}>
              {saved ? '保存時の資料に戻す' : '元記事の資料に戻す'}
            </button>
          </div>}
        </section>

        <section id="editor" className="panel editor-panel" tabIndex={-1} aria-labelledby="editor-heading">
          <div className="editor-heading">
            <span className="editor-icon" aria-hidden="true">↗</span>
            <div><h2 id="editor-heading">{kinds[kind]}の下書き</h2>
              <p>{saved ? draftLabel(saved, work.drafts) : waiting ? '新規作成は待機中' : '新規作成'}
                {!archived && edit && ' · 未保存の入力あり'}
              </p>
            </div>
            {saved && <span className="pill">{archived ? '以前の版' : '保存済み'} · 第 {saved.revision} 版</span>}
          </div>
          {(!actionNotice || !saved) && message}
          {!available ? <p className="empty editor-empty">選んだ版を確認できません。保存済みの一覧から選び直してください。</p>
            : <div className="editor-body">
              {article && <div className="basis-card" data-testid="mentioned-article" data-artifact-id={article.artifact_id}
                data-revision={article.revision}>
                <span className="field-caption">元記事 · {draftLabel(article, work.drafts)} · 第 {article.revision} 版</span>
                <p>{fieldText('headline', article.draft)}</p>
                <button type="button" className="button secondary" disabled={frozen} onClick={() => choose(versionRef(article))}>元記事を開く</button>
              </div>}
              {saved && kind === 'article' && <div className="derive">
                <p>保存済みの第 {saved.revision} 版から作成します。未保存の変更は含みません。</p>
                {(['social', 'site'] as const).map(next => {
                  const from = { kind: next, article: versionRef(saved) };
                  return <button key={next} type="button" data-testid={'new-' + next} className="button secondary"
                    disabled={frozen} onClick={() => choose(from)}>
                    {kinds[next]}を作成{edits[editorKey(from)] && '（編集中）'}
                  </button>;
                })}
              </div>}
              <form key={key} className="draft-form" autoComplete="off" onSubmit={save}>
                {archived && <p className="archived">以前の保存版を表示しています。改訂するには最新の保存版を選んでください。</p>}
                {fields[kind].map(field => {
                  const value = (!archived ? edit?.text[field] : undefined) ?? fieldText(field, saved?.draft);
                  return <Fragment key={field}>
                    <label>{label(kind, field)}
                      <textarea id={field} name={field} value={value} disabled={frozen} readOnly={archived || (waiting && !saved)}
                        rows={field === 'body' ? 6 : 2} aria-invalid={!archived && validation && !validText(value)}
                        onChange={event => update({ [field]: event.target.value })} />
                    </label>
                    {field === 'body' && !acquisition && kind === 'report' && !archived &&
                      <ReportCheckPanel key={readKey} work={work} selection={selection} edit={edit}
                        available={!!refs?.comparison} token={connection.token} frozen={frozen} onCheck={clearStopped}
                        onMismatch={() => stopWithReload('件数の照合')} />}
                  </Fragment>;
                })}
                {!archived && validation && <p className="validation" role="alert">すべての欄に内容を入力してください。</p>}
                {!archived && <button type="submit" data-testid="save-draft" className="button primary save" disabled={frozen || !refs}>
                  <span className="nav-icon page-icon" aria-hidden="true" />
                  {saved ? '改訂版を保存する' : '下書きを保存する'}
                </button>}
              </form>
              {archived && edit && <section className="draft-form" aria-label="未保存の入力">
                <p className="archived">この版で編集中の入力です。必要な部分をコピーしてください。</p>
                {fields[kind].map(field => edit.text[field] !== undefined &&
                  <label key={field}>未保存の{label(kind, field)}
                    <textarea readOnly id={'local-' + field} value={edit.text[field]} />
                  </label>)}
              </section>}
            </div>}
        </section>

        <section id="saved-drafts" className="panel saved-panel" tabIndex={-1} aria-labelledby="saved-heading">
          <div className="panel-heading">
            <h2 id="saved-heading">保存済みの下書き</h2>
            <span className="pill count">{work.drafts.length} 版</span>
          </div>
          {work.drafts.length ? <ul className="saved-list">
            {work.drafts.map(item =>
              <li key={editorKey(item)}>
                <button type="button" disabled={frozen} data-testid="saved-draft" data-artifact-id={item.artifact_id}
                  data-revision={item.revision} data-kind={kindOf(item.draft)} aria-pressed={!!saved && sameVersion(item, saved)}
                  onClick={() => choose(versionRef(item))}>
                  <span className="nav-icon page-icon" aria-hidden="true" />
                  <span>
                    <strong>{kinds[kindOf(item.draft)]} · {draftLabel(item, work.drafts)}</strong>
                    <small className="draft-preview">{'headline' in item.draft ? item.draft.headline : item.draft.body}</small>
                    <small>{isLatest(item, work.drafts) ? '最新の保存版' : '以前の保存版'}{edits[editorKey(item)] && ' · 未保存の入力あり'}</small>
                    <ActionSummary saved={item} now={now} />
                  </span>
                  <span className="pill">第 {item.revision} 版</span>
                </button>
              </li>)}
          </ul> : <p className="empty">保存した版はここから開き直せます。</p>}
          <button className="button secondary" data-testid="new-draft" disabled={frozen || !canOpenNew} onClick={() => choose('new')}>
            ＋ {acquisition ? '新しい記事' : '新しい報告'}{edits.new && '（編集中）'}
          </button>
          {saved && <ActionDesk saved={saved} work={work} editor={actionEditor} outcomeEditor={outcomeEditor} frozen={frozen} submit={submit}
            now={now} clearNotice={clearNotice} message={actionNotice && message} />}
        </section>
        {!frozen && saved && acquisition && <ManuscriptPanel key={key} token={connection.token}
          work={work} saved={saved} frozen={frozen} onCheck={clearStopped}
          onMismatch={() => stopWithReload('原稿の出力')} />}
        {!frozen && saved && kind === 'report' && <ReportPreview key={`${readKey}/${key}`} token={connection.token}
          scope={work.scope} saved={saved} latestReport={latestReport} onCheck={clearStopped}
          onRevise={version => choose(version, true)}
          onMismatch={() => stopWithReload('報告文のプレビュー')} />}
        {!frozen && saved && kind === 'report' && <ReportExport key={key} token={connection.token}
          work={work} saved={saved} frozen={frozen} onCheck={clearStopped}
          onMismatch={() => stopWithReload('比較データの出力')} />}
      </div>
    </div>}
  </Shell>;
}

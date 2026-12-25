import { useLayoutEffect, useRef, useState, type FormEvent } from 'react';
import { deadlineTime } from './actions.ts';
import { ApiError, matchesScope } from './api.ts';
import {
  changedIdeaFields, type ComparedField, buildEstimates, buildInitial, buildPlan, buildResult, decisions, dueReevaluations, estimateFields, optionKey,
  saveIdeas, sourceKey, timeBalance, workPeriods, type EstimateField,
  type Estimate, type Finding, type IdeaOption, type IdeaRecord, type IdeaResult, type IdeaSave,
  type IdeasWork, type InitialOption, type OptionRef,
} from './ideas.ts';
import { displayId, periodLabel } from './model.ts';
import type { SourceVersion } from './contract.ts';
import type { Connection } from './submission.tsx';
import { useReviewTime } from './use-review-time.ts';
import { Shell } from './workspace.tsx';
import './ideas.css';

type Notice = { message: string; error: boolean };
type Attempt = { request: IdeaSave; revision: number; select?: OptionRef };
type Submit = (request: IdeaSave | string, values: FormData, select?: OptionRef) => void;
type EditForm = 'plan' | 'result' | 'estimates';
type SelectionFocus = 'option' | { resultId: string };
type DraftInput = { key?: string; form: 'initial' | EditForm; values: FormData };

function field(values: FormData, name: string) {
  const value = values.get(name);
  return typeof value === 'string' ? value : '';
}

function planFields(values: FormData, suffix = '') {
  return { method: field(values, 'method' + suffix), criteria: field(values, 'criteria' + suffix) };
}

function PlanFields({ suffix = '', required = true }: { suffix?: string; required?: boolean }) {
  return <>
    <label>試験方法<textarea name={'method' + suffix} required={required} rows={2} /></label>
    <label>判定基準<textarea name={'criteria' + suffix} required={required} rows={2} /></label>
  </>;
}

function InitialForm({ work, frozen, submit }: { work: IdeasWork; frozen: boolean; submit: Submit }) {
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (frozen) return;
    const values = new FormData(event.currentTarget);
    function option(index: number): InitialOption {
      const suffix = String(index);
      return {
        name: field(values, 'name' + suffix), proposal: field(values, 'proposal' + suffix),
        demand_hypothesis: field(values, 'hypothesis' + suffix), ...planFields(values, suffix),
      };
    }
    submit(buildInitial(work, field(values, 'question'), [option(1), option(2)]), values);
  }

  return <section className="panel ideas-panel">
    <h2>問いと2つの案を登録</h2>
    <p className="ideas-meta">試験計画は各案に後から追加できます。今入力する場合は、試験方法と判定基準の両方を記入してください。</p>
    <form className="draft-form" data-testid="ideas-create" autoComplete="off" onSubmit={save}>
      <fieldset disabled={frozen} className="ideas-inputs">
        <label>確かめたい問い<textarea name="question" required rows={2} /></label>
        <div className="ideas-two">
          {[1, 2].map(index => <fieldset key={index} className="ideas-option-input ideas-inputs"
            data-testid="ideas-option-input" data-option-index={index}>
            <legend>案 {index}</legend>
            <label>案の名前<input name={'name' + index} required /></label>
            <label>提案内容<textarea name={'proposal' + index} required rows={2} /></label>
            <label>需要の仮説<textarea name={'hypothesis' + index} required rows={2} /></label>
            <PlanFields suffix={String(index)} required={false} />
          </fieldset>)}
        </div>
        <button type="submit" className="button primary" data-testid="ideas-save-initial">2案を保存</button>
      </fieldset>
    </form>
  </section>;
}

function ResultForm({ work, target, frozen, submit, cancel }: {
  work: IdeasWork; target: OptionRef; frozen: boolean; submit: Submit; cancel: () => void;
}) {
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (frozen) return;
    const values = new FormData(event.currentTarget);
    const read = (name: string) => field(values, name);
    submit(buildResult(work, target, {
      start: read('start'), end: read('end'), zone: read('zone'), observed: read('observed'),
      decision: read('decision'), reason: read('reason'), decided: read('decided'), reevaluate: read('reevaluate'),
    }), values);
  }

  return <form className="draft-form" data-testid="ideas-result-form" autoComplete="off" onSubmit={save}>
    <fieldset disabled={frozen} className="ideas-inputs">
      <legend>試験結果と判断</legend>
      <p className="ideas-meta">観測できた結果を入力してください。実測が0件なら、結果欄にそのまま記録できます。</p>
      <div className="ideas-two">
        <label>観測開始日時（含む）<input type="datetime-local" step="1" name="start" required /></label>
        <label>観測終了日時（含まない）<input type="datetime-local" step="1" name="end" required /></label>
      </div>
      <label>記録の UTC オフセット<input name="zone" placeholder="例 +09:00" required /></label>
      <label>観測した結果<textarea name="observed" required rows={3} /></label>
      <label>判断<select name="decision" required defaultValue="">
        <option value="" disabled>選択してください</option>
        {Object.entries(decisions).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>
      <label>判断の理由<textarea name="reason" required rows={2} /></label>
      <div className="ideas-two">
        <label>判断日時<input type="datetime-local" step="1" name="decided" required /></label>
        <label>再評価日時<input type="datetime-local" step="1" name="reevaluate" required /></label>
      </div>
      <div className="ideas-controls">
        <button type="submit" className="button primary" data-testid="ideas-save-result">結果を追記</button>
        <button type="button" className="button secondary" onClick={cancel}>キャンセル</button>
      </div>
    </fieldset>
  </form>;
}

function EstimateForm({ work, row, frozen, submit, cancel }: {
  work: IdeasWork; row: IdeaOption; frozen: boolean; submit: Submit; cancel: () => void;
}) {
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (frozen) return;
    const values = new FormData(event.currentTarget);
    const read = (name: string) => field(values, name);
    const figure = (key: EstimateField) => ({
      value: read(key), unit: read(key + '-unit'), clear: read(key + '-action') === 'clear',
    });
    submit(buildEstimates(work, row.option, {
      estimated_cost: figure('estimated_cost'), expected_gross_profit: figure('expected_gross_profit'),
      estimated_work_time: figure('estimated_work_time'), start: read('start'), end: read('end'),
      zone: read('zone'), basis: read('basis'), burden: read('burden'), clearBurden: read('burden-action') === 'clear',
    }), values, { ...row.option, revision: row.option.revision + 1 });
  }
  return <form className="draft-form" data-testid="ideas-estimates-form" autoComplete="off" onSubmit={save}>
    <fieldset disabled={frozen} className="ideas-inputs">
      <legend>試算と継続負担</legend>
      <p className="ideas-meta">変更する項目だけ入力してください。空欄は前の値を引き継ぎ、0 は数値として保存します。</p>
      <div className="ideas-figures">
        {estimateFields.map(([key, label]) => <fieldset key={key} className="ideas-option-input ideas-inputs">
          <legend>{label}</legend>
          <div className="ideas-amount">
            <label>数値<input name={key} placeholder="例 0" /></label>
            <label>単位<input name={key + '-unit'} placeholder={key === 'estimated_work_time' ? '例 時間' : '例 円'} /></label>
          </div>
          {row[key] && <label>{label}の扱い<select name={key + '-action'}>
            <option value="keep">空欄は前の値を維持</option>
            <option value="clear">未試算に戻す</option>
          </select></label>}
        </fieldset>)}
      </div>
      <p className="ideas-meta">今回入力する数値に共通の期間と根拠です。期間が異なる場合は、分けて保存してください。</p>
      <div className="ideas-figures">
        <label>対象開始日時（含む）<input type="datetime-local" step="1" name="start" /></label>
        <label>対象終了日時（含まない）<input type="datetime-local" step="1" name="end" /></label>
        <label>試算の UTC オフセット<input name="zone" placeholder="例 +09:00" /></label>
      </div>
      <label>試算の根拠<textarea name="basis" rows={2} /></label>
      <label>継続負担<textarea name="burden" rows={2} placeholder="例 返却のたびに点検が必要" /></label>
      {row.recurring_burden && <label>継続負担の扱い<select name="burden-action">
        <option value="keep">空欄は前の値を維持</option>
        <option value="clear">未確認に戻す</option>
      </select></label>}
      <div className="ideas-controls">
        <button type="submit" className="button primary" data-testid="ideas-save-estimates">新しい版に保存</button>
        <button type="button" className="button secondary" onClick={cancel}>キャンセル</button>
      </div>
    </fieldset>
  </form>;
}

function PlanForm({ work, target, frozen, submit, cancel }: {
  work: IdeasWork; target: OptionRef; frozen: boolean; submit: Submit; cancel: () => void;
}) {
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (frozen) return;
    const values = new FormData(event.currentTarget);
    submit(buildPlan(work, target, planFields(values)), values, { ...target, revision: target.revision + 1 });
  }
  return <form className="draft-form" data-testid="ideas-plan-form" autoComplete="off" onSubmit={save}>
    <fieldset disabled={frozen} className="ideas-inputs">
      <legend>新しい版の試験計画</legend>
      <PlanFields />
      <div className="ideas-controls">
        <button type="submit" className="button primary" data-testid="ideas-save-plan">試験計画を保存</button>
        <button type="button" className="button secondary" onClick={cancel}>キャンセル</button>
      </div>
    </fieldset>
  </form>;
}

function FindingLabel({ finding, summary = false }: { finding: Finding; summary?: boolean }) {
  if (finding.state === 'unchecked') return '未確認';
  return <><span className="pill">観測済み</span>{!summary && <p>{finding.detail}</p>}</>;
}

function EstimateLabel({ estimate, summary = false }: { estimate: Estimate | null; summary?: boolean }) {
  if (!estimate) return '未試算';
  return <>
    <strong>{estimate.value} {estimate.unit}</strong>
    {!summary && <p>{estimate.basis}</p>}
    <p className="ideas-meta">{periodLabel(estimate.period)}</p>
  </>;
}

function ComparisonDetails({ row, balance }: { row: IdeaOption; balance: string }) {
  return <dl className="ideas-comparison-details">
    <dt>見込費用</dt><dd data-field="estimated_cost"><EstimateLabel estimate={row.estimated_cost} summary /></dd>
    <dt>見込粗利</dt><dd data-field="expected_gross_profit"><EstimateLabel estimate={row.expected_gross_profit} summary /></dd>
    <dt>見込工数</dt><dd data-field="estimated_work_time"><EstimateLabel estimate={row.estimated_work_time} summary /></dd>
    <dt>時間の過不足</dt><dd data-field="time-balance" aria-live="polite"><strong>{balance}</strong></dd>
    <dt>継続負担</dt><dd data-field="recurring_burden">{row.recurring_burden ?? '未確認'}</dd>
    <dt>不満・困り事</dt><dd data-field="complaints"><FindingLabel finding={row.complaints} summary /></dd>
    <dt>支払い意思</dt><dd data-field="willingness_to_pay"><FindingLabel finding={row.willingness_to_pay} summary /></dd>
  </dl>;
}

function Sources({ sources, refs }: { sources: IdeaRecord['sources']; refs: SourceVersion[] }) {
  if (!refs.length) return null;
  const keys = new Set(refs.map(sourceKey));
  return <details className="ideas-sources">
    <summary>引用した出典版（{keys.size}件）</summary>
    <ul>
      {sources.filter(item => keys.has(sourceKey(item.evidence.source))).map(({ evidence, region, observed_at }) =>
        <li key={sourceKey(evidence.source)} data-testid="ideas-source"
          data-source-id={evidence.source.source_id} data-revision={evidence.source.revision}>
          <p>{evidence.locator}</p>
          <dl className="ideas-details">
            <dt>出典 ID・版</dt><dd>{evidence.source.source_id} · 第 {evidence.source.revision} 版</dd>
            <dt>地域</dt><dd>{region}</dd>
            <dt>観測時点</dt><dd><time dateTime={observed_at}>{observed_at}</time></dd>
            <dt>取得時点</dt><dd><time dateTime={evidence.acquired_at}>{evidence.acquired_at}</time></dd>
            {evidence.published_at && <><dt>公開時点</dt><dd><time dateTime={evidence.published_at}>{evidence.published_at}</time></dd></>}
            {evidence.period && <><dt>資料の対象期間</dt><dd>{periodLabel(evidence.period)}</dd></>}
            <dt>利用条件</dt><dd>{evidence.usage_terms}</dd>
          </dl>
        </li>)}
    </ul>
  </details>;
}

function resultLabel(item: IdeaResult, ids: string[]) {
  return decisions[item.decision] + ' · ' + periodLabel(item.period) + ' · 判断 ' + displayId(item.result_id, ids);
}

function ResultHistory({ rows, sources, resultIds }: {
  rows: IdeaResult[]; sources: IdeaRecord['sources']; resultIds: string[];
}) {
  if (!rows.length) return <p className="ideas-meta" data-testid="ideas-no-result">試験結果は未記録です。</p>;
  return <ul className="ideas-results" aria-label="この版の試験結果">
    {rows.map(item => <li key={item.result_id} tabIndex={-1} aria-label={resultLabel(item, resultIds)}
      data-testid="ideas-result" data-result-id={item.result_id}>
      <p><span className="pill">{decisions[item.decision]}</span></p>
      <dl className="ideas-details">
        <dt>観測期間</dt><dd>{periodLabel(item.period)}</dd>
        <dt>観測した結果</dt><dd>{item.observed}</dd>
        <dt>判断の理由</dt><dd>{item.reason}</dd>
        <dt>判断日時</dt><dd><time dateTime={item.decided_at}>{item.decided_at}</time></dd>
        <dt>再評価日時</dt><dd><time dateTime={item.reevaluate_at}>{item.reevaluate_at}</time></dd>
      </dl>
      <Sources sources={sources} refs={item.source_versions} />
    </li>)}
  </ul>;
}

const fieldNames: Record<ComparedField, string> = {
  name: '案の名前', proposal: '提案内容と出典', demand_hypothesis: '需要の仮説',
  complaints: '不満・困り事', willingness_to_pay: '支払い意思',
  estimated_cost: '見込費用', expected_gross_profit: '見込粗利', estimated_work_time: '見込工数',
  recurring_burden: '継続負担', test_plan: '試験計画',
};

function VersionValue({ row, field, sources }: {
  row: IdeaOption; field: ComparedField; sources: IdeaRecord['sources'];
}) {
  switch (field) {
    case 'name':
    case 'demand_hypothesis': return row[field];
    case 'proposal': return <>{row.proposal}<Sources sources={sources} refs={row.source_versions} /></>;
    case 'complaints':
    case 'willingness_to_pay': {
      const finding = row[field];
      return <><FindingLabel finding={finding} />
        {finding.state === 'observed' && <Sources sources={sources} refs={finding.source_versions} />}</>;
    }
    case 'estimated_cost':
    case 'expected_gross_profit':
    case 'estimated_work_time': return <EstimateLabel estimate={row[field]} />;
    case 'recurring_burden': return row.recurring_burden ?? '未確認';
    case 'test_plan': return row.test_plan ? <>
      <p>試験方法　{row.test_plan.method}</p><p>判定基準　{row.test_plan.criteria}</p>
    </> : '未作成';
  }
}

function VersionChanges({ selected, latest, sources }: {
  selected: IdeaOption; latest: IdeaOption; sources: IdeaRecord['sources'];
}) {
  const [open, setOpen] = useState(false);
  const changes = changedIdeaFields(selected, latest);
  if (!changes) return null;
  if (!changes.length) return <p className="ideas-meta">この案の内容は最新の第 {latest.option.revision} 版と同じです。</p>;

  return <section className="ideas-changes" data-testid="ideas-changes">
    <button type="button" className="button secondary" aria-expanded={open} onClick={() => setOpen(!open)}>
      {open ? '変更点を閉じる' : '最新版と比べる（' + changes.length + '項目）'}
    </button>
    {open && <>
      <p className="ideas-meta">選択中の版から変わった項目です。結果の追記先は選択中の版のままです。</p>
      {changes.map(field => <div key={field} data-change={field}>
        <h3>{fieldNames[field]}</h3>
        <dl className="ideas-two">
          {[selected, latest].map(row => <div key={row.option.revision} data-version={row.option.revision}>
            <dt>{row === selected ? '選択中' : '最新'} · 第 {row.option.revision} 版</dt>
            <dd><VersionValue row={row} field={field} sources={sources} /></dd>
          </div>)}
        </dl>
      </div>)}
    </>}
  </section>;
}

function Comparison({ rows, results, resultIds, selectedId, disabled, select }: {
  rows: IdeaOption[]; results: IdeaResult[]; resultIds: string[]; selectedId: string;
  disabled: boolean; select: (ref: OptionRef, focus: SelectionFocus) => void;
}) {
  const [index, setIndex] = useState(0);
  const [minutes, setMinutes] = useState('');
  const periods = workPeriods(rows);
  const ids = rows.map(row => row.option.option_id);
  const hasDetails = rows.some(row =>
    row.estimated_cost !== null || row.expected_gross_profit !== null || row.estimated_work_time !== null
    || row.recurring_burden !== null || row.complaints.state === 'observed' || row.willingness_to_pay.state === 'observed');
  return <section className="ideas-comparison" aria-labelledby="ideas-comparison-heading" data-testid="ideas-comparison">
    <h3 id="ideas-comparison-heading">保存済みの最新版を比較</h3>
    {!hasDetails && <p className="ideas-meta" data-testid="ideas-comparison-empty">
      費用・粗利・工数は未試算、継続負担・不満・支払い意思は未確認です。
    </p>}
    {periods.length > 0 && <>
      <div className="ideas-time">
        <label>見込工数の対象期間
          <select value={index} data-testid="ideas-period" onChange={event => {
            setIndex(Number(event.target.value));
            setMinutes('');
          }}>
            {periods.map((period, i) => <option key={i} value={i}>{periodLabel(period)}</option>)}
          </select>
        </label>
        <label>使える時間（分）
          <input inputMode="numeric" autoComplete="off" data-testid="ideas-minutes"
            value={minutes} onChange={event => setMinutes(event.target.value)} placeholder="例 150" />
        </label>
      </div>
      <p className="ideas-meta">{periodLabel(periods[index])} に使える時間を0以上の整数で入力します。
        期間の変更や読み直しで入力は消えます。保存や送信は行いません。</p>
    </>}
    <ul className="ideas-two ideas-options" aria-label="比較する案">
      {rows.map(row => {
        const id = row.option.option_id;
        const history = results.filter(item => item.option.option_id === id);
        return <li key={id} data-testid="ideas-comparison-option" data-option-id={id} data-revision={row.option.revision}>
          <button type="button" className="candidate-card" data-testid="ideas-option"
            data-option-id={id} aria-pressed={selectedId === id} disabled={disabled}
            onClick={() => select(row.option, 'option')}>
            <strong>{row.name}</strong>
            <span className="ideas-card-proposal">{row.proposal}</span>
            <span className="ideas-meta">案 {displayId(id, ids)} · 第 {row.option.revision} 版</span>
          </button>
          {hasDetails && <ComparisonDetails row={row} balance={timeBalance(row.estimated_work_time, periods[index], minutes)} />}
          {history.length > 0 && <details className="ideas-judgments">
            <summary>この案の試験結果と判断（全版 {history.length}件）</summary>
            {history.map(item => <button key={item.result_id} type="button" className="button secondary ideas-review-target"
              data-testid="ideas-judgment" data-result-id={item.result_id} disabled={disabled}
              onClick={() => select(item.option, { resultId: item.result_id })}>
              第 {item.option.revision} 版 · {decisions[item.decision]} · 判断 {displayId(item.result_id, resultIds)}
              <br />{item.decided_at} の理由と結果を開く
            </button>)}
          </details>}
        </li>;
      })}
    </ul>
  </section>;
}

function OptionDetail({ row, sources }: { row: IdeaOption; sources: IdeaRecord['sources'] }) {
  const { complaints, willingness_to_pay: willingness, test_plan: plan } = row;
  return <dl className="ideas-details">
    <dt>提案内容</dt><dd>{row.proposal}<Sources sources={sources} refs={row.source_versions} /></dd>
    <dt>需要の仮説</dt><dd>{row.demand_hypothesis}</dd>
    <dt>不満・困り事</dt><dd>
      <FindingLabel finding={complaints} />
      {complaints.state === 'observed' && <Sources sources={sources} refs={complaints.source_versions} />}
    </dd>
    <dt>支払い意思</dt><dd>
      <FindingLabel finding={willingness} />
      {willingness.state === 'observed' && <Sources sources={sources} refs={willingness.source_versions} />}
    </dd>
    <dt>見込費用</dt><dd><EstimateLabel estimate={row.estimated_cost} /></dd>
    <dt>見込粗利</dt><dd><EstimateLabel estimate={row.expected_gross_profit} /></dd>
    <dt>見込工数</dt><dd><EstimateLabel estimate={row.estimated_work_time} /></dd>
    <dt>継続負担</dt><dd>{row.recurring_burden ?? '未確認'}</dd>
    {plan
      ? <><dt>試験方法</dt><dd>{plan.method}</dd><dt>判定基準</dt><dd>{plan.criteria}</dd></>
      : <><dt>試験計画</dt><dd>未作成</dd></>}
  </dl>;
}

export function IdeaWorkspace({ token, work, activity, reload }: Omit<Connection, 'reload'> & {
  work: IdeasWork; reload: () => Promise<IdeasWork | undefined>;
}) {
  const panel = useRef<HTMLDivElement>(null);
  const restore = useRef<(DraftInput & { confirmed: IdeasWork }) | null>(null);
  const inFlight = useRef(false);
  const status = useRef<HTMLDivElement>(null);
  const detail = useRef<HTMLElement>(null);
  const focusSelection = useRef<SelectionFocus | null>(null);
  const [checking, setChecking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<Attempt>();
  const [notice, setNotice] = useState<Notice>();
  const [selection, setSelection] = useState<OptionRef>();
  const [edit, setEdit] = useState<{ key: string; form: EditForm }>();

  const operationInProgress = busy || !!activity || checking;
  const frozen = operationInProgress || !!pending;
  const record = work.record;
  const resultIds = record?.results.map(result => result.result_id) ?? [];
  const now = useReviewTime(record?.results.map(result => deadlineTime(result.reevaluate_at)) ?? []);
  const latest = new Map<string, IdeaOption>();
  for (const row of record?.options ?? []) {
    const { option_id, revision } = row.option;
    const previous = latest.get(option_id);
    if (!previous || previous.option.revision < revision) latest.set(option_id, row);
  }
  const selected = selection && record?.options.find(row => optionKey(row.option) === optionKey(selection))
    || latest.values().next().value;
  const key = selected && optionKey(selected.option);
  const current = selected && latest.get(selected.option.option_id);
  const latestSelected = selected && current === selected;
  const trialForm = selected?.test_plan ? 'result' : latestSelected ? 'plan' : undefined;
  const editing = edit && edit.key === key && (edit.form === 'estimates' ? latestSelected : edit.form === trialForm)
    ? edit.form : undefined;
  const form = record ? editing : 'initial';
  const editingBeforeSave = editing !== undefined && !pending;
  const navigationDisabled = operationInProgress || editingBeforeSave;
  const optionIds = [...latest.keys()];
  // 再読中は入力を DOM から外す。閲覧できた同じ仕事・案・版のフォームだけに戻す。
  useLayoutEffect(() => {
    const draft = restore.current;
    if (!draft || operationInProgress || draft.confirmed !== work) return;
    restore.current = null;
    if (frozen || draft.key !== key || draft.form !== form) {
      setEdit(undefined);
      return;
    }
    const editor = panel.current?.querySelector<HTMLFormElement>('form.draft-form');
    if (!editor) return;
    draft.values.forEach((value, name) => {
      const input = editor.elements.namedItem(name);
      if (typeof value === 'string' && (input instanceof HTMLInputElement
        || input instanceof HTMLSelectElement || input instanceof HTMLTextAreaElement)) input.value = value;
    });
  }, [form, frozen, key, operationInProgress, work]);

  const due = record && !activity && !checking ? dueReevaluations(record, new Date(now).toISOString()) : [];

  useLayoutEffect(() => {
    const focus = focusSelection.current;
    focusSelection.current = null;
    if (activity || checking || !focus) return;
    if (focus === 'option') {
      detail.current?.focus();
      return;
    }
    const result = detail.current?.querySelector<HTMLLIElement>('[data-result-id="' + focus.resultId + '"]');
    result?.focus({ preventScroll: true });
    result?.scrollIntoView({ block: 'start' });
  }, [activity, checking, selection]);

  useLayoutEffect(() => {
    if (activity || checking) return;
    if (notice && (notice.error || document.activeElement === document.body)) {
      status.current?.focus();
    }
  }, [activity, checking, notice]);

  function select(ref: OptionRef, focus: SelectionFocus | null = null) {
    if (navigationDisabled || inFlight.current) return;
    restore.current = null;
    focusSelection.current = focus;
    // 同じ案・版への操作でも、選択を描画してから移動先へフォーカスする。
    setSelection({ ...ref });
    setEdit(undefined);
  }

  function captureDraft(values?: FormData): DraftInput | undefined {
    if (frozen || !form) return;
    const editor = panel.current?.querySelector<HTMLFormElement>('form.draft-form');
    if (editor) return { key, form, values: values ?? new FormData(editor) };
  }

  async function reloadDraft(draft?: DraftInput) {
    restore.current = null;
    setChecking(true);
    let confirmed: IdeasWork | undefined;
    try {
      confirmed = await reload();
    } finally {
      if (draft && confirmed && matchesScope(confirmed.scope, work.scope)) {
        restore.current = { ...draft, confirmed };
      } else if (draft) {
        setEdit(undefined);
      }
    }
  }

  async function refresh() {
    if (inFlight.current || checking || activity === 'refreshing') return;
    inFlight.current = true;
    const draft = captureDraft();
    try {
      await reloadDraft(draft);
    } finally {
      setChecking(false);
      inFlight.current = false;
    }
  }

  async function send(attempt: Attempt, values?: FormData) {
    if (inFlight.current || activity || checking || (pending && pending !== attempt)) return;
    inFlight.current = true;
    restore.current = null;
    const draft = values && captureDraft(values);
    setBusy(true);
    setNotice(undefined);
    try {
      try {
        const saved = await saveIdeas(token, attempt.request, attempt.revision);
        setNotice({ message: '保存しました · 仕事の第 ' + saved + ' 版', error: false });
        setPending(undefined);
        setEdit(undefined);
        if (attempt.select) setSelection(attempt.select);
      } catch (error) {
        if (!(error instanceof ApiError) || error.code === 'unavailable') {
          setPending(attempt);
          setNotice({ message: '保存結果を確認できません。同じ内容で再試行できます。', error: true });
          return;
        }
        const message = {
          invalid_input: '入力を保存できませんでした。内容を確認してください。',
          too_large: '保存できる本文の大きさを超えています。',
          conflict: '仕事が更新されました。読み直した版を確認してから入力してください。',
          denied: '保存の許可を確認できません。',
        }[error.code];
        setNotice({ message, error: true });
        if (error.code !== 'denied') setPending(undefined);
        if (error.code === 'invalid_input' || error.code === 'too_large') return;
        await reloadDraft(draft);
        return;
      }
      setChecking(true);
      await reload();
    } finally {
      setChecking(false);
      setBusy(false);
      inFlight.current = false;
    }
  }

  function submit(request: IdeaSave | string, values: FormData, select?: OptionRef) {
    if (frozen || inFlight.current) return;
    if (typeof request === 'string') {
      setNotice({ message: request, error: true });
      return;
    }
    void send({ request, revision: (work.revision ?? 0) + 1, select }, values);
  }

  function updateEdit(form?: EditForm) {
    restore.current = null;
    if (form && selected && key) {
      setSelection(selected.option);
      setEdit({ key, form });
    } else {
      setEdit(undefined);
    }
    setNotice(undefined);
  }

  function cancelEdit() {
    updateEdit();
    const selector = editing === 'estimates' ? '.ideas-estimates-toggle' : '.ideas-edit-toggle';
    detail.current?.querySelector<HTMLButtonElement>(selector)?.focus();
  }

  return <Shell title="事業探索">
    <div ref={panel} className="ideas">
      <header className="hero ideas-header">
        <div>
          <h1>事業案の比較</h1>
          <p>問いに対する案を比べ、試験結果と次の判断を残します。</p>
        </div>
        <button type="button" className="button refresh" data-testid="ideas-refresh"
          disabled={busy || checking || activity === 'refreshing'} onClick={() => void refresh()}>
          読み直す
        </button>
      </header>
      {(checking || activity === 'refreshing') ? <div className="state-panel" role="status">仕事を読み込んでいます…</div>
        : activity === 'unavailable' ? <div className="state-panel" role="alert">仕事を読み込めませんでした。</div>
          : <>
            {notice && <div ref={status} tabIndex={-1} className={notice.error ? 'notice error' : 'notice'}
              role={notice.error ? 'alert' : 'status'}>
              <span>{notice.message}</span>
              {pending && <>
                <span>再試行では、表示中の案や版を切り替えても元の保存内容を送ります。</span>
                <button type="button" className="button secondary" data-testid="ideas-retry"
                  disabled={busy} onClick={() => void send(pending)}>同じ内容で再試行</button>
              </>}
            </div>}
            {!record ? <InitialForm work={work} frozen={frozen} submit={submit} />
              : selected && <>
                <section className="panel ideas-panel">
                  <h2>確かめたい問い</h2>
                  <p className="ideas-question">{record.question}</p>
                  <p className="ideas-meta" data-testid="ideas-revision">仕事の保存記録 · 第 {work.revision} 版</p>
                  <Comparison key={work.revision} rows={[...latest.values()]} results={record.results} resultIds={resultIds}
                    selectedId={selected.option.option_id} disabled={navigationDisabled} select={select} />
                </section>
                {due.length > 0 && <section className="panel ideas-panel" aria-labelledby="ideas-due-heading"
                  data-testid="ideas-due-reviews">
                  <h2 id="ideas-due-heading">見直し時期を迎えた判断</h2>
                  <p className="ideas-meta">過去の判断も表示します。</p>
                  <ul className="ideas-results">
                    {due.map(({ option: row, result }) => <li key={result.result_id}>
                      <p className="ideas-meta">
                        再評価日時 <time dateTime={result.reevaluate_at}>{result.reevaluate_at}</time>
                      </p>
                      <p className="ideas-review-reason">{result.reason}</p>
                      <button type="button" className="button secondary ideas-review-target" data-testid="ideas-due-review"
                        data-result-id={result.result_id} data-option-id={row.option.option_id}
                        data-revision={row.option.revision} disabled={navigationDisabled}
                        onClick={() => select(result.option, { resultId: result.result_id })}>
                        {row.name} · 案 {displayId(row.option.option_id, optionIds)} · 第 {row.option.revision} 版
                        <br />{resultLabel(result, resultIds)}を開く
                      </button>
                    </li>)}
                  </ul>
                </section>}
                <section className="panel ideas-panel" ref={detail} tabIndex={-1} aria-labelledby="ideas-detail-heading"
                  data-testid="ideas-option-detail" data-option-id={selected.option.option_id} data-revision={selected.option.revision}>
                  <h2 id="ideas-detail-heading">{selected.name}</h2>
                  <p className="ideas-meta">案 ID {selected.option.option_id}</p>
                  <label className="ideas-version">案の版
                    <select data-testid="ideas-version" value={selected.option.revision} disabled={navigationDisabled} onChange={event => {
                      const ref = { ...selected.option, revision: Number(event.target.value) };
                      select(ref);
                    }}>
                      {record.options.filter(row => row.option.option_id === selected.option.option_id)
                        .sort((a, b) => b.option.revision - a.option.revision).map(row =>
                          <option key={row.option.revision} value={row.option.revision}>第 {row.option.revision} 版</option>)}
                    </select>
                  </label>
                  {current && current !== selected && <VersionChanges
                    key={key + ':' + current.option.revision} selected={selected} latest={current} sources={record.sources} />}
                  <OptionDetail row={selected} sources={record.sources} />
                  <div className="ideas-history" key={key}>
                    <h3>試験結果と判断の履歴</h3>
                    <ResultHistory rows={record.results.filter(item => optionKey(item.option) === key)}
                      sources={record.sources} resultIds={resultIds} />
                    <div className="ideas-controls">
                      {trialForm && <button type="button" className="button secondary ideas-edit-toggle"
                        data-testid={selected.test_plan ? 'ideas-add-result' : 'ideas-add-plan'} aria-expanded={editing === trialForm}
                        disabled={frozen || editing === 'estimates'} onClick={() => updateEdit(editing ? undefined : trialForm)}>
                        {editing === trialForm ? '入力欄を閉じる' : selected.test_plan ? '結果を追記する' : '試験計画を追加する'}
                      </button>}
                      {latestSelected && <button type="button" className="button secondary ideas-estimates-toggle"
                        data-testid="ideas-add-estimates" aria-expanded={editing === 'estimates'}
                        disabled={frozen || !!editing && editing !== 'estimates'} onClick={() => updateEdit(editing ? undefined : 'estimates')}>
                        {editing === 'estimates' ? '入力欄を閉じる' : '試算を入力する'}
                      </button>}
                    </div>
                    {editingBeforeSave && <p className="ideas-meta">
                      案や版を切り替える前に、保存するか入力欄を閉じてください。読み直した後も、この版を編集できる場合に入力が残ります。
                    </p>}
                    {editing === 'estimates'
                      && <EstimateForm work={work} row={selected} submit={submit} frozen={frozen} cancel={cancelEdit} />}
                    {editing === 'result'
                      && <ResultForm work={work} target={selected.option} submit={submit} frozen={frozen} cancel={cancelEdit} />}
                    {editing === 'plan'
                      && <PlanForm work={work} target={selected.option} submit={submit} frozen={frozen} cancel={cancelEdit} />}
                  </div>
                </section>
              </>}
          </>}
    </div>
  </Shell>;
}

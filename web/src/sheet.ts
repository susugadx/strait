import type { Evidence, Period, SaveDraft, Scope, SourceVersion, Version } from './contract.ts';
import type { Outcome } from './outcomes.ts';
import type { ActionHistory } from './actions.ts';
import type { UnitCost, UnitCostSources } from './unit-cost.ts';
import { sameVersion, validText } from './model.ts';

export type SheetPurpose = 'acquisition' | 'client_operations';
type Article = {
  kind: 'article';
  theme: string;
  rationale: string;
  demand_hypothesis: string;
  headline: string;
  body: string;
  metric: string;
  source_versions: SourceVersion[];
};
type Derived = {
  kind: 'social' | 'site';
  article: Version;
  body: string;
  metric: string;
  source_versions: SourceVersion[];
};
type Report = {
  body: string;
  uncertainties: string;
  next_steps: string;
  before: SourceVersion;
  after: SourceVersion;
};
export type SheetDraft = Article | Derived | Report;
export type SheetSave = SaveDraft<SheetPurpose, SheetDraft>;

export type Count = { state: 'measured'; value: string } | { state: 'not_acquired' };
export interface Observation {
  subject_id: string;
  period: Period;
  event_definition: string;
  reception_definition: string;
  unit: '件';
  events: Count;
  receptions: Count;
  unit_cost_sources?: UnitCostSources;
}

export const changes = { decreased: '減少', unchanged: '不変', increased: '増加', unknown: '不明' };
export const assessments = {
  both_decreased_cause_unknown: 'イベントも実受付も減りました。原因は未確定です。',
  check_measurement: '実受付は変わっていません。計測経路を点検してください。',
  pending: '未取得の値があります。確認できるまで判断を保留します。',
  unchanged: 'イベントも実受付も件数に変化はありません。',
  other_changes: '件数に変化があります。各指標の推移を確認してください。',
};
interface Comparison {
  events: keyof typeof changes;
  receptions: keyof typeof changes;
  assessment: keyof typeof assessments;
}

export type References = { evidence: Evidence[] } & (
  | { comparison: null; content: string[] }
  | { comparison: Comparison; content: Observation[]; unit_cost?: UnitCost }
);
export interface SheetVersion extends Version {
  draft: SheetDraft;
  references: References;
  actions: ActionHistory[];
}
export interface Memo {
  evidence: Evidence;
  content: string;
}

export interface SheetWork {
  canRecordAction: boolean;
  canRecordOutcome: boolean;
  outcomes: Outcome[];
  memos: Memo[];
  scope: Scope<SheetPurpose>;
  objective: string;
  latest: References | null;
  drafts: SheetVersion[];
}

export const kinds = { article: '記事', social: 'SNS原稿', site: 'サイト修正案', report: '顧客向け報告' };
export type Kind = keyof typeof kinds;
export type Selection = Version | 'new' | { kind: Derived['kind']; article: Version };

export function versionRef({ artifact_id, revision }: Version): Version {
  return { artifact_id, revision };
}

function versionKey({ artifact_id, revision }: Version) {
  return `${artifact_id}/${revision}`;
}

export function editorKey(selection: Selection) {
  if (selection === 'new') return selection;
  if ('article' in selection) return `${selection.kind}/${versionKey(selection.article)}`;
  return versionKey(selection);
}

export function kindOf(draft: SheetDraft): Kind {
  return 'kind' in draft ? draft.kind : 'report';
}

export function sourceRefs({ evidence }: References) {
  return evidence.map(({ source: { source_id, revision } }) => ({ source_id, revision }));
}

export function sameSources(left: SourceVersion[], right: Evidence[]) {
  return left.length === right.length && left.every(({ source_id, revision }, i) =>
    source_id === right[i].source.source_id && revision === right[i].source.revision);
}

export function memoKey(source: SourceVersion) {
  return `${source.source_id}/${source.revision}`;
}

export function selectMemos(work: SheetWork, refs: SourceVersion[]): References | undefined {
  if (work.scope.purpose !== 'acquisition' || !refs.length) return;
  const remaining = new Map(work.memos.map(m => [memoKey(m.evidence.source), m]));
  const evidence: Evidence[] = [];
  const content: string[] = [];
  for (const ref of refs) {
    const key = memoKey(ref);
    const memo = remaining.get(key);
    if (!memo) return;
    remaining.delete(key);
    evidence.push(memo.evidence);
    content.push(memo.content);
  }
  return { comparison: null, evidence, content };
}

export interface Edit {
  refs: SourceVersion[];
  text: Partial<Record<Field, string>>;
}

// 編集中は版の組だけを覚える。再読込で閲覧できなくなった資料の内容は再利用しない。
export function resolveSheet(work: SheetWork, selection: Selection, edit?: Edit) {
  const saved = selection !== 'new' && 'artifact_id' in selection
    ? work.drafts.find(item => sameVersion(item, selection)) : undefined;
  const derived = selection !== 'new' && 'article' in selection ? selection
    : saved && 'article' in saved.draft ? saved.draft : undefined;
  const article = derived && work.drafts.find(item => sameVersion(item, derived.article));
  const kind = saved ? kindOf(saved.draft) : derived?.kind ?? (work.scope.purpose === 'acquisition' ? 'article' : 'report');
  const original = saved?.references ?? article?.references;
  const latest = work.latest ?? undefined;
  let references = original ?? latest;
  if (edit && !(references && sameSources(edit.refs, references.evidence))) {
    references = latest && sameSources(edit.refs, latest.evidence) ? latest : selectMemos(work, edit.refs);
  }
  const available = selection === 'new' || (('artifact_id' in selection ? !!saved : true) && (!derived || !!article));
  // 版が見つからない選択を、新規作成で使う最新資料に置き換えない。
  return { saved, kind, article, references: available ? references : undefined, original, available };
}

export const fields = {
  article: ['theme', 'rationale', 'demand_hypothesis', 'headline', 'body', 'metric'],
  social: ['body', 'metric'],
  site: ['body', 'metric'],
  report: ['body', 'uncertainties', 'next_steps'],
} as const;
export type Field = typeof fields[Kind][number];

export function fieldText(field: Field, draft?: SheetDraft): string {
  return draft && Object.hasOwn(draft, field) ? (draft as Partial<Record<Field, string>>)[field] ?? '' : '';
}

export function buildDraft(sheet: ReturnType<typeof resolveSheet>, edit?: Edit): SheetDraft | undefined {
  const { saved, kind, references, article, available } = sheet;
  if (!available || !references) return;
  const value = (field: Field) => edit?.text[field] ?? fieldText(field, saved?.draft);
  if (!fields[kind].every(field => validText(value(field)))) return;
  const refs = sourceRefs(references);
  const body = value('body');
  if (kind === 'report') {
    return { body, uncertainties: value('uncertainties'), next_steps: value('next_steps'), before: refs[0], after: refs[1] };
  }
  const metric = value('metric');
  if (kind === 'article') {
    return {
      kind, body, metric, theme: value('theme'), rationale: value('rationale'),
      demand_hypothesis: value('demand_hypothesis'), headline: value('headline'), source_versions: refs,
    };
  }
  if (!article) return;
  return { kind, body, metric, article: versionRef(article), source_versions: refs };
}

export function countLabel(count: Count) {
  return count.state === 'not_acquired' ? '未取得' : count.value + ' 件';
}

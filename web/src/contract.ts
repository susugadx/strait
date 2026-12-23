export type Purpose = 'sales' | 'acquisition' | 'client_operations' | 'exploration';

const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
export function isId(value: unknown): value is string {
  return typeof value === 'string' && uuid.test(value) && value !== '00000000-0000-0000-0000-000000000000';
}

export interface Scope<P extends Purpose = 'sales'> {
  business_id: string;
  purpose: P;
  work_id: string;
}

export interface ComparisonTarget {
  region: string;
  industry: string;
}

export interface Period {
  start_at: string;
  end_at: string;
  time_zone: string;
}

export interface SourceVersion {
  source_id: string;
  revision: number;
}

export interface Evidence {
  source: SourceVersion;
  locator: string;
  acquired_at: string;
  published_at: string | null;
  period: Period | null;
  usage_terms: string;
}

export interface Candidate {
  candidate_id: string;
  name: string;
  in_comparison: boolean;
  region: string | null;
  industry: string | null;
  checked_at: string;
  proposal_basis: string;
  unverified: string[];
  evidence: Evidence[];
}

export interface DraftContent {
  candidate_id: string;
  proposal: string;
  outreach: string;
  source_versions: SourceVersion[];
  outcome_versions: { outcome_id: string; revision: number }[];
}

export interface SavedDraft {
  artifact_id: string;
  revision: number;
  draft: DraftContent;
  cited_sources: Evidence[];
  cited_metrics: unknown[];
}

export interface Work {
  operation: 'read_work';
  scope: Scope;
  target: ComparisonTarget;
  period: Period;
  candidates: Candidate[];
  metrics: unknown[];
  drafts: SavedDraft[];
}

export interface SaveDraft<P extends Purpose = 'sales', Content = DraftContent> {
  operation: 'save_draft';
  scope: Scope<P>;
  request_id: string;
  target: { mode: 'create' } | { mode: 'revise'; artifact_id: string; revision: number };
  draft: Content;
}

export interface Version {
  artifact_id: string;
  revision: number;
}

export type ContactKind = 'contacted' | 'no_reply' | 'replied' | 'lost';

export interface ContactEvent extends Version {
  kind: ContactKind;
  note: string;
  recorded_at: string;
}

export interface RecordContact extends Version {
  operation: 'record_contact';
  scope: Scope;
  request_id: string;
  kind: ContactKind;
  note: string;
}

export type Change = SaveDraft | RecordContact;

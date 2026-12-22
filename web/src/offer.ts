import { revisionNumber, sourceVersion, text, validEvidence } from './sales-evidence.ts';
import { isId, type Evidence, type Scope, type Version, type Work } from './contract.ts';
import { citation, section } from './markdown.ts';
import { sameVersion } from './model.ts';
import { sameSources } from './sheet.ts';

export type Offer = {
  kind: 'proposal';
  artifactId: string;
  revision: number;
  candidateId: string;
  name: string;
  markdown: string;
  body: string;
  refs: ReturnType<typeof evidenceDetails>[];
};

// 出力しない出典項目も、操作直前の再読取で同じ資料を確認するために保持する。
function evidenceDetails({ source, acquired_at, published_at, period, locator, usage_terms }: Evidence) {
  return [source.source_id, source.revision, acquired_at, published_at,
    period?.start_at ?? null, period?.end_at ?? null, period?.time_zone ?? null, locator, usage_terms] as const;
}

function matchesEvidence(cited: Evidence, candidateEvidence: Evidence[]) {
  const matches = candidateEvidence.filter(item => item?.source?.source_id === cited.source.source_id
    && item.source.revision === cited.source.revision);
  if (matches.length !== 1 || !validEvidence(matches[0])) return false;
  const found = evidenceDetails(matches[0]);
  return evidenceDetails(cited).every((value, index) => value === found[index]);
}

export function selectOffer(work: Work, scope: Scope, version: Version): Offer | undefined {
  if (work?.operation !== 'read_work' || scope?.purpose !== 'sales' || work.scope?.purpose !== scope.purpose
    || !isId(scope.business_id) || work.scope.business_id !== scope.business_id
    || !isId(scope.work_id) || work.scope.work_id !== scope.work_id
    || !isId(version?.artifact_id) || !revisionNumber(version.revision)
    || !Array.isArray(work.drafts) || !Array.isArray(work.candidates)) return;

  const versions = work.drafts.filter(item => item && sameVersion(item, version));
  if (versions.length !== 1) return;
  const { draft, cited_sources, cited_metrics } = versions[0];
  if (!isId(draft?.candidate_id) || !text(draft.proposal) || !text(draft.outreach)
    || !Array.isArray(draft.outcome_versions) || draft.outcome_versions.length !== 0
    || !Array.isArray(cited_metrics) || cited_metrics.length !== 0) return;

  const recipients = work.candidates.filter(item => item?.candidate_id === draft.candidate_id);
  if (recipients.length !== 1) return;
  const { name, evidence } = recipients[0];
  if (!text(name) || !Array.isArray(evidence) || !Array.isArray(draft.source_versions)
    || !Array.isArray(cited_sources) || !draft.source_versions.every(sourceVersion)
    || !cited_sources.every(validEvidence) || !sameSources(draft.source_versions, cited_sources)
    || (evidence.length === 0) !== (cited_sources.length === 0)) return;

  const keys = new Set(cited_sources.map(({ source }) => `${source.source_id}/${source.revision}`));
  if (keys.size !== cited_sources.length || !cited_sources.every(item => matchesEvidence(item, evidence))) return;

  const { artifact_id: artifactId, revision } = version;
  const candidateId = draft.candidate_id;
  const markdown = [
    '# 社内用の営業提案',
    section('保存版', `原稿ID: ${artifactId}\n版: ${revision}`),
    section('宛先', `宛先名: ${name}\n候補ID: ${candidateId}`),
    section('提案本文', draft.proposal),
    section('引用した出典', cited_sources.map(citation).join('\n\n') || '引用なし'),
  ].join('\n\n') + '\n';
  return { kind: 'proposal', artifactId, revision, candidateId, name, markdown, body: draft.outreach,
    refs: cited_sources.map(evidenceDetails) };
}

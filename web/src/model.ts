import type { Candidate, ComparisonTarget, ContactKind, DraftContent, Period, SavedDraft, Version } from './contract.ts';

export function comparisonCandidates(candidates: Candidate[], filter: ComparisonTarget) {
  const region = filter.region.trim();
  const industry = filter.industry.trim();
  return candidates.filter((candidate) => candidate.in_comparison
    && (!region || candidate.region?.trim() === region)
    && (!industry || candidate.industry?.trim() === industry));
}

export function displayId(id: string, ids: string[]) {
  const suffix = id.slice(-8);
  return ids.some((other) => other !== id && other.endsWith(suffix)) ? id : suffix;
}

export function draftLabel(version: Version, drafts: SavedDraft[]) {
  return '原稿 ' + displayId(version.artifact_id, drafts.map((draft) => draft.artifact_id));
}

export function sameVersion(left: Version, right: Version) {
  return left.artifact_id === right.artifact_id && left.revision === right.revision;
}

export function isLatest(version: Version, drafts: SavedDraft[]) {
  return !drafts.some((draft) => draft.artifact_id === version.artifact_id && draft.revision > version.revision);
}

export function draftContent(candidate: Candidate, saved: SavedDraft | undefined, proposal: string, outreach: string): DraftContent {
  return {
    candidate_id: candidate.candidate_id,
    proposal,
    outreach,
    source_versions: saved?.draft.source_versions ?? candidate.evidence.map((evidence) => evidence.source),
    outcome_versions: [],
  };
}

export function validText(value: string) {
  return /\P{White_Space}/u.test(value) && !value.includes('\0');
}

export const contactLabels: Record<ContactKind, string> = {
  contacted: '接触記録済・返信未確認',
  no_reply: '無返信を確認',
  replied: '返信あり',
  lost: '失注',
};

export const contactActions: Record<ContactKind, string> = {
  contacted: '接触を記録',
  no_reply: '無返信を確認',
  replied: '返信あり',
  lost: '失注を記録',
};

export function nextContact(last: ContactKind | undefined): ContactKind[] {
  switch (last) {
    case undefined:
      return ['contacted'];
    case 'contacted':
    case 'no_reply':
      return ['no_reply', 'replied', 'lost'];
    case 'replied':
      return ['replied', 'lost'];
    case 'lost':
      return [];
  }
}

export function date(timestamp: string) {
  return timestamp.slice(0, 10).replaceAll('-', '/');
}

// 共通契約で両端のオフセットは time_zone と一致する。端末時刻に換算しない。
export function periodLabel({ start_at, end_at, time_zone }: Period) {
  const local = (stamp: string) => {
    const clock = stamp.slice(11).replace(/(?:Z|[+-]\d\d:\d\d)$/, '').replace(/^(\d\d:\d\d):00$/, '$1');
    return `${date(stamp)} ${clock}`;
  };
  return `${local(start_at)} 〜 ${local(end_at)} 未満（UTC${time_zone}）`;
}

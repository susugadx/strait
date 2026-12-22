import { evidenceTime, text, validEvidence } from './sales-evidence.ts';
import { isId, type ComparisonTarget, type Work } from './contract.ts';
import { comparisonCandidates } from './model.ts';
import { csvLine, formulaCandidate } from './report-rows.ts';

const header = [
  '事業ID', '目的', '仕事ID', '候補ID', '会社名', '地域', '業種', '確認日時', '提案の根拠', '未確認点',
  '出典ID', '出典版', '所在', '取得日時', '公開日時', '利用条件',
  '開始日時（以上）', '終了日時（未満）', 'UTCオフセット',
];

export function candidateCsv(work: Work, filter: ComparisonTarget, candidateId?: string): string | undefined {
  if (work.scope.purpose !== 'sales' || !isId(work.scope.business_id) || !isId(work.scope.work_id)) return;
  const visible = comparisonCandidates(work.candidates, filter);
  const selected = candidateId === undefined ? visible : visible.filter(candidate => candidate.candidate_id === candidateId);
  if (!selected.length) return;

  const { business_id, purpose, work_id } = work.scope;
  const lines = [csvLine(header)];
  const ids = new Set<string>();
  for (const candidate of selected) {
    const { candidate_id, name, region, industry, checked_at, proposal_basis, unverified, evidence } = candidate;
    if (!isId(candidate_id) || ids.has(candidate_id) || candidate.in_comparison !== true
      || !text(name) || !text(proposal_basis) || !evidenceTime(checked_at)
      || (region !== null && !text(region)) || (industry !== null && !text(industry))
      || !Array.isArray(unverified) || !unverified.every(text)
      || !Array.isArray(evidence) || !evidence.length || !evidence.every(validEvidence)) return;
    ids.add(candidate_id);

    const candidateCells = [
      business_id, purpose, work_id, candidate_id, name, region ?? '', industry ?? '',
      checked_at, proposal_basis, JSON.stringify(unverified),
    ];
    for (const { source, locator, acquired_at, published_at, usage_terms, period } of evidence) {
      const values = [
        ...candidateCells, source.source_id, String(source.revision), locator, acquired_at, published_at ?? '', usage_terms,
        period?.start_at ?? '', period?.end_at ?? '', period ? 'UTC' + period.time_zone : '',
      ];
      if (values.some(formulaCandidate)) return;
      lines.push(csvLine(values));
    }
  }
  return lines.join('\r\n') + '\r\n';
}

import type { Version } from './contract.ts';
import { sameVersion } from './model.ts';
import { csvLine, formulaCandidate } from './report-rows.ts';
import type { SheetWork } from './sheet.ts';
import type { Basis } from './unit-cost.ts';

const header = [
  '事業ID', '目的', '仕事ID', '根拠', '報告ID', '報告版',
  '前期出典ID', '前期出典版', '後期出典ID', '後期出典版',
  '対象ID', '開始日時（以上）', '終了日時（未満）', 'UTCオフセット',
  '費用出典ID', '費用出典版', '費用所在', '費用取得日時', '費用公開日時', '費用利用条件',
  '費用明細の受付定義', '費用単位', '費用状態', '費用値', '費用確度',
  '受付出典ID', '受付出典版', '受付所在', '受付取得日時', '受付公開日時', '受付利用条件',
  '受付明細の受付定義', '受付単位', '受付状態', '受付値', '受付確度',
  '結果状態', '整数商（円）', '余り（円）', '結果確度',
];

function basisCells({ evidence, content }: Basis<'円' | '件'>) {
  const { source, locator, acquired_at, published_at, usage_terms } = evidence;
  const { reception_definition, unit, observation } = content;
  return [
    source.source_id, String(source.revision), locator, acquired_at, published_at ?? '', usage_terms,
    reception_definition, unit, observation.state,
    ...(observation.state === 'measured' ? [observation.value, observation.finality] : ['', '']),
  ];
}

// 受理済みの仕事から指定版を取り出す。指定版が消えても最新の根拠には切り替えない。
export function unitCsv(work: SheetWork, version?: Version): string | undefined {
  const { business_id, purpose, work_id } = work.scope;
  if (purpose !== 'client_operations') return;

  const saved = version && work.drafts.find(item => sameVersion(item, version));
  const refs = version ? saved?.references : work.latest;
  if (!refs?.comparison || !refs.unit_cost) return;

  const [before, after] = refs.evidence;
  const { subject_id, period } = refs.content[1];
  const { cost, receptions, result } = refs.unit_cost;
  const values = [
    business_id, purpose, work_id,
    ...(saved ? ['保存時', saved.artifact_id, String(saved.revision)] : ['最新', '', '']),
    before.source.source_id, String(before.source.revision), after.source.source_id, String(after.source.revision),
    subject_id, period.start_at, period.end_at, 'UTC' + period.time_zone,
    ...basisCells(cost), ...basisCells(receptions), result.state,
    ...(result.state === 'calculated' ? [result.quotient_yen, result.remainder_yen, result.finality] : ['', '', '']),
  ];
  if (values.some(formulaCandidate)) return;
  return csvLine(header) + '\r\n' + csvLine(values) + '\r\n';
}

import { actionTime } from './actions.ts';
import type { Evidence, Period, SourceVersion } from './contract.ts';
import { memoKey, type Count, type Observation, type References } from './sheet.ts';

export interface UnitCostSources {
  cost: SourceVersion;
  receptions: SourceVersion;
}

type Finality = 'provisional' | 'final';
type Reading = { state: 'measured'; value: string; finality: Finality } | { state: 'not_acquired' };
export interface Basis<Unit extends '円' | '件'> {
  evidence: Evidence & { period: Period };
  content: {
    subject_id: string;
    reception_definition: string;
    unit: Unit;
    observation: Reading;
  };
}

export interface UnitCost {
  cost: Basis<'円'>;
  receptions: Basis<'件'>;
  result: { state: 'calculated'; quotient_yen: string; remainder_yen: string; finality: Finality }
    | { state: 'zero_receptions' } | { state: 'not_acquired' };
}

export function quantity(value: unknown): value is string {
  return typeof value === 'string' && /^(0|[1-9][0-9]{0,19})$/.test(value)
    && BigInt(value) <= 18446744073709551615n;
}

// 表示するのはサーバーが返した結果。商と余りから元の費用を復元できるかを整数で照合する。
export function matchesResult(cost: Reading, receptions: Reading, result: unknown): result is UnitCost['result'] {
  if (!result || typeof result !== 'object' || Array.isArray(result) || !('state' in result)) return false;
  const size = Object.keys(result).length;
  if (cost.state === 'not_acquired' || receptions.state === 'not_acquired') {
    return size === 1 && result.state === 'not_acquired';
  }
  if (receptions.value === '0') return size === 1 && result.state === 'zero_receptions';
  if (size !== 4 || result.state !== 'calculated'
    || !('quotient_yen' in result) || !quantity(result.quotient_yen)
    || !('remainder_yen' in result) || !quantity(result.remainder_yen)
    || !('finality' in result)) return false;
  const count = BigInt(receptions.value);
  const remainder = BigInt(result.remainder_yen);
  return result.finality === (cost.finality === 'final' && receptions.finality === 'final' ? 'final' : 'provisional')
    && remainder < count && BigInt(result.quotient_yen) * count + remainder === BigInt(cost.value);
}

function countValue(count: Count) {
  return count.state === 'measured' ? count.value : null;
}

// 取得・公開の表記差は許す。期間では同じ瞬間でも集計に用いた時差を区別する。
function instant(stamp: string) {
  const { second, micros } = actionTime(stamp.toUpperCase());
  return Number.isFinite(second) ? [second, micros] : stamp;
}

function interval(period: Period | null) {
  return period && [instant(period.start_at), instant(period.end_at), period.time_zone];
}

function metadata({ period, acquired_at, published_at, locator, usage_terms }: Evidence) {
  return [interval(period), instant(acquired_at), published_at && instant(published_at), locator, usage_terms];
}

function detailKey({ content, evidence }: Basis<'円' | '件'>) {
  const { unit, subject_id, reception_definition, observation } = content;
  return JSON.stringify([unit, subject_id, reception_definition, countValue(observation),
    observation.state === 'measured' ? observation.finality : null, metadata(evidence)]);
}

function summaryKey(row: Observation, evidence: Evidence) {
  const refs = row.unit_cost_sources;
  return JSON.stringify(['summary', row.subject_id, interval(row.period), row.event_definition,
    row.reception_definition, row.unit, countValue(row.events), countValue(row.receptions),
    refs && [memoKey(refs.cost), memoKey(refs.receptions)], metadata(evidence)]);
}

// 明細だけを訂正しても後期の集計は別版になる。同じ出典版を再利用する場合は内容も同じであること。
export function consistentUnitCosts(reports: References[]) {
  const versions = new Map<string, string>();
  function accept(evidence: Evidence, key: string) {
    const version = memoKey(evidence.source);
    const previous = versions.get(version);
    if (previous !== undefined) return previous === key;
    versions.set(version, key);
    return true;
  }
  for (const refs of reports) {
    if (!refs.comparison) continue;
    for (const [index, source] of refs.evidence.entries()) {
      if (!accept(source, summaryKey(refs.content[index], source))) return false;
    }
    if (!refs.unit_cost) continue;
    for (const detail of [refs.unit_cost.cost, refs.unit_cost.receptions]) {
      if (!accept(detail.evidence, detailKey(detail))) return false;
    }
  }
  return true;
}

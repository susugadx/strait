import { compareTime, sourceTime } from './actions.ts';
import { isId, type Evidence, type SourceVersion } from './contract.ts';
import { validText } from './model.ts';

export function revisionNumber(value: number) {
  return Number.isInteger(value) && value > 0 && value <= 2147483647;
}

export function sourceVersion(value: SourceVersion) {
  return isId(value?.source_id) && revisionNumber(value.revision);
}

export function text(value: unknown): value is string {
  return typeof value === 'string' && validText(value);
}

export function evidenceTime(value: unknown): value is string {
  return typeof value === 'string' && sourceTime(value.toUpperCase());
}

export function validEvidence(item: Evidence) {
  if (!item || !sourceVersion(item.source) || !evidenceTime(item.acquired_at)
    || !text(item.locator) || !text(item.usage_terms)
    || (item.published_at !== null && !evidenceTime(item.published_at))) return false;
  const period = item.period;
  if (period === null) return true;
  const offset = (stamp: string) => stamp.toUpperCase().replace(/Z$/, '+00:00').slice(-6);
  return !!period && evidenceTime(period.start_at) && evidenceTime(period.end_at)
    && period.time_zone === offset(period.start_at) && period.time_zone === offset(period.end_at)
    && compareTime(period.start_at, period.end_at) < 0;
}

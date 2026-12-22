import { ApiError, matchesScope, resultOf } from './api.ts';
import { isId, type Scope } from './contract.ts';

export type FileMedium = 'search_console' | 'ga4';
type FileCell = { value: string; finality: 'provisional' | 'final' } | { value: null; finality: null };

export interface FileDay {
  day: string;
  total: FileCell | null;
  impressions: FileCell | null;
  details: { label: string; cell: FileCell }[];
}

interface FileReport {
  format: 1;
  source_id: string;
  revision: number;
  medium: FileMedium;
  property_id: string;
  region: 'JP';
  period_start: string;
  period_end: string;
  days: FileDay[];
}

export interface FileReportResult {
  report: FileReport;
  acquired_at: string;
  available_at: string;
}

const dayMs = 86_400_000;
const maxDays = 3660;
const maxDetails = 10_000;
const maxCount = 9_223_372_036_854_775_807n;

function fields(value: unknown, keys: string[]): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    && Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));
}

function dayNumber(value: unknown): number {
  if (typeof value !== 'string' || !/^\d{4}-\d\d-\d\d$/.test(value) || value.startsWith('0000-')) return NaN;
  const date = new Date(value + 'T00:00:00Z');
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value
    ? date.getTime() / dayMs : NaN;
}

function utcTime(value: unknown): value is string {
  return typeof value === 'string'
    && /^\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d\.\d{6}Z$/.test(value)
    && Number.isFinite(dayNumber(value.slice(0, 10)));
}

function validRevision(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value > 0 && value <= 2_147_483_647;
}

export function fileRevision(input: string): number | undefined {
  if (!/^[1-9][0-9]{0,9}$/.test(input)) return undefined;
  const revision = Number(input);
  return validRevision(revision) ? revision : undefined;
}

function labelText(value: unknown): value is string {
  if (typeof value !== 'string' || value.length === 0 || value.length > 512
    || /[\p{Cc}\p{Cs}]|^\p{White_Space}|\p{White_Space}$/u.test(value)) return false;
  return [...value].length <= 256;
}

function cell(value: unknown): value is FileCell {
  if (!fields(value, ['value', 'finality'])) return false;
  if (value.value === null) return value.finality === null;
  return typeof value.value === 'string' && /^(0|[1-9][0-9]{0,18})$/.test(value.value)
    && BigInt(value.value) <= maxCount && (value.finality === 'provisional' || value.finality === 'final');
}

function fileDay(value: unknown): value is FileDay {
  if (!fields(value, ['day', 'total', 'impressions', 'details']) || typeof value.day !== 'string'
    || (value.total !== null && !cell(value.total)) || (value.impressions !== null && !cell(value.impressions))
    || !Array.isArray(value.details) || value.details.length > maxDetails) return false;
  if (value.impressions !== null) {
    return value.total !== null && value.details.length === 0;
  }
  if (value.total === null && value.details.length === 0) return false;

  const labels = new Set<string>();
  let sum = 0n;
  for (const detail of value.details) {
    if (!fields(detail, ['label', 'cell']) || !labelText(detail.label) || labels.has(detail.label) || !cell(detail.cell)) return false;
    labels.add(detail.label);
    if (detail.cell.value !== null) sum += BigInt(detail.cell.value);
  }
  return value.total === null || value.total.value === null || BigInt(value.total.value) >= sum;
}

function fileReport(value: unknown, medium: FileMedium, revision?: number): value is FileReport {
  if (!fields(value, ['format', 'source_id', 'revision', 'medium', 'property_id', 'region', 'period_start', 'period_end', 'days'])
    || value.format !== 1 || !isId(value.source_id) || !validRevision(value.revision) || value.medium !== medium
    || (revision !== undefined && value.revision !== revision) || !labelText(value.property_id) || value.region !== 'JP'
    || !Array.isArray(value.days) || value.days.length < 1 || value.days.length > maxDays) return false;
  const start = dayNumber(value.period_start);
  const end = dayNumber(value.period_end);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start || end - start >= maxDays) return false;

  let previous = start - 1;
  let impressions;
  let detailCount = 0;
  const levels = new Set<FileCell['finality']>();
  for (const day of value.days) {
    if (!fileDay(day)) return false;
    const current = dayNumber(day.day);
    if (!Number.isFinite(current) || current <= previous || current > end) return false;
    const hasImpressions = day.impressions !== null;
    if (hasImpressions && medium !== 'search_console') return false;
    if (impressions !== undefined && hasImpressions !== impressions) return false;
    previous = current;
    impressions = hasImpressions;
    detailCount += day.details.length;
    if (detailCount > maxDetails) return false;
    for (const item of [day.total, day.impressions, ...day.details.map(detail => detail.cell)]) {
      if (item?.finality) levels.add(item.finality);
    }
    if (levels.size > 1) return false;
  }
  return true;
}

export async function readFileReport(token: string, scope: Scope<'acquisition'>, medium: FileMedium,
  revision: number | undefined, signal: AbortSignal): Promise<FileReportResult> {
  const result = await resultOf(token, '/api/file-report', {
    operation: 'read_file_report', scope, medium, ...(revision === undefined ? {} : { revision }),
  }, signal);
  if (!fields(result, ['operation', 'scope', 'report', 'acquired_at', 'available_at'])
    || result.operation !== 'read_file_report' || !matchesScope(result.scope, scope)
    || !fileReport(result.report, medium, revision) || !utcTime(result.acquired_at) || !utcTime(result.available_at)
    || result.acquired_at.slice(0, 10) <= result.report.period_end || result.acquired_at > result.available_at) {
    throw new ApiError('unavailable');
  }
  return { report: result.report, acquired_at: result.acquired_at, available_at: result.available_at };
}

export function isFileDayInPeriod(report: FileReport, day: string): boolean {
  return day >= report.period_start && day <= report.period_end && Number.isFinite(dayNumber(day));
}

export function adjacentFileDay(report: FileReport, day: string, direction: -1 | 1): string | undefined {
  if (!isFileDayInPeriod(report, day)
    || (direction === -1 && day === report.period_start) || (direction === 1 && day === report.period_end)) return undefined;
  return new Date((dayNumber(day) + direction) * dayMs).toISOString().slice(0, 10);
}

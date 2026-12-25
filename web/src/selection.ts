import { ApiError, matchesScope, resultOf } from './api.ts';
import { sourceTime } from './actions.ts';
import { isId, type Scope } from './contract.ts';
import { validText } from './model.ts';

export type SelectionRead =
  | { operation: 'selection_members'; view_id: string }
  | { operation: 'pending_selection'; batch_id: string };

export type Repeatable =
  | { operation: 'save_selection'; view_id: string; region: string; industry: string }
  | { operation: 'freeze_selection'; view_id: string; batch_id: string; candidate_ids: string[] };

export type SelectionWrite = Repeatable
  | { operation: 'finish_selection'; batch_id: string; candidate_id: string };

export interface Member {
  candidate_id: string;
  display_name: string;
  run_id: string;
  source_id: string;
  source_revision: number;
}

type DetailRequest =
  | { operation: 'selection_detail'; view_id: string; candidate_id: string }
  | { operation: 'pending_detail'; batch_id: string; candidate_id: string };

export interface Detail extends Member {
  checked_at: string;
  acquired_at: string;
  proposal_basis: string;
  unverified: string[];
}

// 確認用の一覧と固定する ID は同じ候補から作る。解除で最終ページが消えたら前のページを開く。
export function selectionPage(rows: Member[], requested: number, checked: ReadonlySet<string>, selectedOnly = false, query = '') {
  const size = 25;
  const isChecked = (row: Member) => checked.has(row.candidate_id);
  const chosen = rows.filter(isChecked);
  const needle = query.trim().toLowerCase();
  const matching = needle ? rows.filter(row => row.display_name.toLowerCase().includes(needle)
    || row.candidate_id.includes(needle) || row.source_id.includes(needle)) : rows;
  const matchingSelected = needle ? matching.filter(isChecked) : chosen;
  const listed = selectedOnly ? matchingSelected : matching;
  const pages = Math.ceil(listed.length / size);
  const index = Math.max(0, Math.min(requested, pages - 1));
  const offset = index * size;
  const visible = listed.slice(offset, offset + size);
  return {
    index,
    visible,
    first: visible.length ? offset + 1 : 0,
    last: offset + visible.length,
    pages,
    matched: listed.length,
    selected: chosen.map(row => row.candidate_id),
    outside: chosen.length - matchingSelected.length,
  };
}

function selectionText(value: unknown): value is string {
  return typeof value === 'string' && validText(value) && !/\p{Surrogate}/u.test(value);
}

export function condition(value: string) {
  return selectionText(value) && [...value].length <= 256;
}

// 書込内容は応答に含めない。操作ごとに同じ ID を要求前と受領時に照合する。
function receiptIds(request: SelectionRead | SelectionWrite | DetailRequest): Record<string, string> {
  switch (request.operation) {
    case 'save_selection':
    case 'selection_members':
      return { view_id: request.view_id };
    case 'freeze_selection':
      return { view_id: request.view_id, batch_id: request.batch_id };
    case 'pending_selection':
      return { batch_id: request.batch_id };
    case 'selection_detail':
      return { view_id: request.view_id, candidate_id: request.candidate_id };
    case 'pending_detail':
    case 'finish_selection':
      return { batch_id: request.batch_id, candidate_id: request.candidate_id };
  }
}

function member(value: unknown): value is Member {
  if (!value || typeof value !== 'object' || Object.keys(value).length !== 5) return false;
  const row = value as Record<string, unknown>;
  return isId(row.candidate_id) && isId(row.run_id) && isId(row.source_id)
    && selectionText(row.display_name)
    && typeof row.source_revision === 'number' && Number.isInteger(row.source_revision)
    && row.source_revision >= 1 && row.source_revision <= 2_147_483_647;
}

function members(value: unknown): value is Member[] {
  return Array.isArray(value) && value.length <= 1000
    && value.every((row, i) => member(row) && (!i || row.candidate_id > value[i - 1].candidate_id));
}

async function receipt(token: string, scope: Scope, request: SelectionRead | SelectionWrite | DetailRequest,
                       signal?: AbortSignal) {
  const ids = receiptIds(request);
  if (scope.purpose !== 'sales' || !isId(scope.business_id) || !isId(scope.work_id)
    || !ids || !Object.values(ids).every(isId)) {
    throw new ApiError('invalid_input');
  }
  if (request.operation === 'save_selection' && (!condition(request.region) || !condition(request.industry))) {
    throw new ApiError('invalid_input');
  }
  if (request.operation === 'freeze_selection') {
    const candidates = request.candidate_ids;
    if (!Array.isArray(candidates) || !candidates.length || candidates.length > 1000
      || !candidates.every(isId) || new Set(candidates).size !== candidates.length) throw new ApiError('invalid_input');
  }
  const result = await resultOf(token, '/api/selection', { ...request, scope }, signal);
  if (!result || result.operation !== request.operation || !matchesScope(result.scope, scope)
    || Object.entries(ids).some(([key, value]) => result[key] !== value)) {
    throw new ApiError('unavailable');
  }
  return result;
}

export async function selection(token: string, scope: Scope, request: SelectionRead | SelectionWrite,
                                signal?: AbortSignal): Promise<Member[] | undefined> {
  const result = await receipt(token, scope, request, signal);
  if (request.operation === 'selection_members' || request.operation === 'pending_selection') {
    if (Object.keys(result).length !== 4 || !members(result.members)) throw new ApiError('unavailable');
    return result.members;
  }
  if (Object.keys(result).length !== 2 + Object.keys(receiptIds(request)).length) {
    throw new ApiError('unavailable');
  }
}

function matchesDetail(value: unknown, expected: Member): value is Detail {
  if (!value || typeof value !== 'object' || Object.keys(value).length !== 9) return false;
  const row = value as Record<string, unknown>;
  return row.candidate_id === expected.candidate_id && row.display_name === expected.display_name
    && row.run_id === expected.run_id && row.source_id === expected.source_id
    && row.source_revision === expected.source_revision
    && sourceTime(row.checked_at) && row.checked_at.endsWith('Z')
    && sourceTime(row.acquired_at) && row.acquired_at.endsWith('Z')
    && selectionText(row.proposal_basis) && Array.isArray(row.unverified) && row.unverified.every(selectionText);
}

export async function selectionDetail(token: string, scope: Scope, list: SelectionRead, row: Member,
                                      signal?: AbortSignal): Promise<Detail> {
  if (!member(row)) throw new ApiError('invalid_input');
  const candidate_id = row.candidate_id;
  let request: DetailRequest;
  switch (list.operation) {
    case 'selection_members':
      request = { operation: 'selection_detail', view_id: list.view_id, candidate_id };
      break;
    case 'pending_selection':
      request = { operation: 'pending_detail', batch_id: list.batch_id, candidate_id };
      break;
    default:
      throw new ApiError('invalid_input');
  }
  const result = await receipt(token, scope, request, signal);
  if (Object.keys(result).length !== 5 || Object.keys(result.scope as object).length !== 3
    || !matchesDetail(result.detail, row)) throw new ApiError('unavailable');
  return result.detail;
}

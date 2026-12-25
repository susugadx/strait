import type { ContactEvent, RecordContact, SaveDraft, Scope, Version, Work } from './contract.ts';
import { isId } from './contract.ts';
import type { SheetPurpose, SheetSave, SheetWork } from './sheet.ts';
import { parseSheet } from './read-sheet.ts';
import type { RecordOutcome } from './outcomes.ts';
import type { RecordAction } from './actions.ts';

const tokenKey = 'strait.web.bearer';
const tokenPattern = /^[0-9a-fA-F]{64}$/;

export function readToken(browser: Pick<Window, 'location' | 'history' | 'sessionStorage'>) {
  const { pathname, search, hash } = browser.location;
  if (hash) {
    const candidate = /^#token=([0-9a-fA-F]{64})$/.exec(hash)?.[1] ?? null;
    browser.history.replaceState(null, '', pathname + search);
    try {
      if (candidate) {
        browser.sessionStorage.setItem(tokenKey, candidate);
      } else {
        browser.sessionStorage.removeItem(tokenKey);
      }
    } catch {
      // 保存を禁止されたブラウザーでも、受け取ったトークンはこの画面で使える。
    }
    return candidate;
  }

  try {
    const token = browser.sessionStorage.getItem(tokenKey);
    return token && tokenPattern.test(token) ? token : null;
  } catch {
    return null;
  }
}

type ErrorCode = 'invalid_input' | 'denied' | 'conflict' | 'unavailable' | 'too_large';
export class ApiError extends Error {
  readonly code: ErrorCode;

  constructor(code: ErrorCode) {
    super(code);
    this.code = code;
  }
}

function asRecord(value: unknown): Record<string, unknown> | undefined {
  return typeof value === 'object' && value !== null ? value as Record<string, unknown> : undefined;
}

function unavailable(): never {
  throw new ApiError('unavailable');
}

type OperationPath = '/api/work' | '/api/contact' | '/api/action' | '/api/outcome' | '/api/research' | '/api/file-report' | '/api/selection';

// 手動確認の一覧は件数だけでは本文の大きさが決まらない。展開後のバイト数を数える。
async function selectionBody(response: Response): Promise<unknown> {
  const reader = response.body?.getReader();
  if (!reader) return unavailable();
  try {
    if (!/^application\/json(?:\s*;\s*charset\s*=\s*(?:"utf-8"|utf-8))?$/i.test(response.headers.get('content-type') ?? '')) {
      return unavailable();
    }
    const decoder = new TextDecoder('utf-8', { fatal: true });
    let bytes = 0;
    let json = '';
    while (true) {
      const { done, value } = await reader.read();
      if (done) return JSON.parse(json + decoder.decode());
      bytes += value.byteLength;
      if (bytes > 4 * 1024 * 1024) return unavailable();
      json += decoder.decode(value, { stream: true });
    }
  } catch {
    return unavailable();
  } finally {
    void reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

async function post(token: string, path: '/api/context' | OperationPath, input: object, signal?: AbortSignal) {
  const timeout = AbortSignal.timeout(15_000);
  const response = await fetch(path, {
    method: 'POST',
    credentials: 'omit',
    redirect: 'error',
    cache: 'no-store',
    referrerPolicy: 'no-referrer',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
    body: JSON.stringify(input),
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
  });

  if (response.status === 401 || response.status === 403) {
    throw new ApiError('denied');
  }
  if (response.status === 413) {
    throw new ApiError('too_large');
  }

  const body = asRecord(await (path === '/api/selection' ? selectionBody(response) : response.json()));
  if (body?.status === 'error') {
    switch (body.code) {
      case 'invalid_input':
      case 'denied':
      case 'conflict':
      case 'unavailable':
        throw new ApiError(body.code);
    }
  }

  if (!response.ok || !body) {
    throw new ApiError('unavailable');
  }
  return body;
}

type DraftScope = Scope | Scope<SheetPurpose>;
type DeskScope = DraftScope | Scope<'exploration'>;

function isScope(value: unknown): value is DeskScope {
  const scope = asRecord(value);
  return (scope?.purpose === 'sales' || scope?.purpose === 'acquisition' || scope?.purpose === 'client_operations'
    || scope?.purpose === 'exploration')
    && isId(scope.business_id) && isId(scope.work_id);
}

function isDraftScope(value: unknown): value is DraftScope {
  return isScope(value) && value.purpose !== 'exploration';
}

export function matchesScope(value: unknown, scope: DeskScope): boolean {
  return isScope(value) && value.purpose === scope.purpose
    && value.business_id === scope.business_id && value.work_id === scope.work_id;
}

export async function resultOf(token: string, path: OperationPath, request: object, signal?: AbortSignal) {
  const body = await post(token, path, request, signal);
  return body.status === 'ok' ? asRecord(body.result) : unavailable();
}

export async function readContext(token: string, signal?: AbortSignal): Promise<{
  scope: DeskScope;
  researchDemo: boolean;
  selectionDemo?: true;
}> {
  const body = await post(token, '/api/context', {}, signal);
  if (!isScope(body.scope)) return unavailable();
  const { business_id, work_id, purpose } = body.scope;
  if (body.selection_demo === true) {
    if (purpose !== 'sales' || body.research_demo === true) return unavailable();
    return { scope: { business_id, work_id, purpose }, researchDemo: false, selectionDemo: true };
  }
  return {
    scope: { business_id, work_id, purpose },
    researchDemo: purpose === 'sales' && body.research_demo === true,
  };
}

export function readWork(token: string, scope: Scope, signal?: AbortSignal): Promise<Work>;
export function readWork(token: string, scope: Scope<SheetPurpose>, signal?: AbortSignal): Promise<SheetWork>;
export async function readWork(token: string, scope: DraftScope, signal?: AbortSignal): Promise<Work | SheetWork> {
  if (!isDraftScope(scope)) return unavailable();
  const result = await resultOf(token, '/api/work', { operation: 'read_work', scope }, signal);
  if (result?.operation !== 'read_work' || !matchesScope(result.scope, scope)) {
    return unavailable();
  }
  if (scope.purpose !== 'sales') return parseSheet(scope, result) ?? unavailable();
  if (!Array.isArray(result.candidates) || !Array.isArray(result.drafts) || !Array.isArray(result.metrics)) {
    return unavailable();
  }
  return result as unknown as Work;
}

export async function saveDraft(token: string, request: SaveDraft | SheetSave): Promise<Version> {
  if (!isDraftScope(request.scope)) return unavailable();
  const result = await resultOf(token, '/api/work', request);
  if (result?.operation !== 'save_draft' || !matchesScope(result.scope, request.scope)
    || result.request_id !== request.request_id || !isId(result.artifact_id)) {
    return unavailable();
  }

  const { target } = request;
  const revision = target.mode === 'create' ? 1 : target.revision + 1;
  if (result.revision !== revision || (target.mode === 'revise' && result.artifact_id !== target.artifact_id)) {
    return unavailable();
  }
  return { artifact_id: result.artifact_id, revision };
}

async function requestContacts(token: string, input: { operation: 'list_contacts'; scope: Scope } | RecordContact, signal?: AbortSignal) {
  const result = await resultOf(token, '/api/contact', input, signal);
  if (!Array.isArray(result?.events)) {
    return unavailable();
  }
  return result.events as ContactEvent[];
}

export function readContacts(token: string, scope: Scope, signal?: AbortSignal) {
  return requestContacts(token, { operation: 'list_contacts', scope }, signal);
}

export function recordContact(token: string, request: RecordContact) {
  return requestContacts(token, request);
}

export async function recordOutcome(token: string, request: RecordOutcome) {
  const result = await resultOf(token, '/api/outcome', request);
  if (result?.operation !== 'record_outcome' || !matchesScope(result.scope, request.scope)
    || result.request_id !== request.request_id || result.implementation_id !== request.implementation_id
    || result.outcome_id !== request.outcome_id || result.revision !== request.expected_revision + 1) {
    return unavailable();
  }
}

export async function recordAction(token: string, request: RecordAction) {
  const result = await resultOf(token, '/api/action', request);
  if (result?.operation !== 'record_action' || !matchesScope(result.scope, request.scope)
    || result.request_id !== request.request_id || result.action_id !== request.action_id
    || result.artifact_id !== request.artifact_id || result.revision !== request.revision) {
    return unavailable();
  }
}

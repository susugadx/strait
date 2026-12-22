import { isId, type Scope, type Work } from './contract.ts';

type Conditions = Pick<Work, 'target' | 'period'>;

export interface ResearchRequest extends Conditions {
  operation: 'request_research';
  scope: Scope;
  request_id: string;
}

export type ResearchStatus =
  | { state: 'pending' | 'leased' | 'unknown' }
  | { state: 'done'; candidate_count: number; source_count: number };

export function researchRequest(work: Work, retry: ResearchRequest | null): ResearchRequest {
  if (retry) return retry;
  return {
    operation: 'request_research',
    scope: { ...work.scope },
    request_id: crypto.randomUUID(),
    target: { ...work.target },
    period: { ...work.period },
  };
}

export function researchId(input: string) {
  const id = input.trim().toLowerCase();
  return isId(id) ? id : null;
}

export function researchReceipt(result: Record<string, unknown>, request: ResearchRequest) {
  if (result.operation !== request.operation || result.request_id !== request.request_id
    || !isId(result.run_id)) return null;
  return result.run_id;
}

export function researchStatus(result: Record<string, unknown>, runId: string): ResearchStatus | null {
  if (result.operation !== 'read_research' || result.run_id !== runId) return null;
  switch (result.state) {
    case 'pending':
    case 'leased':
    case 'unknown':
      if ('candidate_count' in result || 'source_count' in result) return null;
      return { state: result.state };
    case 'done':
      if (result.candidate_count !== 2 || (result.source_count !== 1 && result.source_count !== 2)) return null;
      return { state: 'done', candidate_count: result.candidate_count, source_count: result.source_count };
    default:
      return null;
  }
}

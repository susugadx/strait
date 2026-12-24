import type { Scope, Version } from './contract.ts';
import { sameVersion, validText } from './model.ts';
import type { Outcome } from './outcomes.ts';
import { versionRef, type SheetPurpose, type SheetWork } from './sheet.ts';

export const judgments = { deferred: '保留', accepted: '実施済み', rejected: '見送り' };
type Disposition = keyof typeof judgments;
type Decision = { note: string } & (
  | { disposition: 'deferred'; performed_at: null; review_at: string }
  | { disposition: 'accepted'; performed_at: string; review_at: string }
  | { disposition: 'rejected'; performed_at: null; review_at: null }
);
export type ActionEvent = Version & Decision & {
  action_id: string;
  recorded_at: string;
  implementation_id: string | null;
};
export type ActionHistory = [ActionEvent, ...ActionEvent[]];
export type RecordAction = Version & Decision & {
  operation: 'record_action';
  scope: Scope<SheetPurpose>;
  request_id: string;
  action_id: string;
};

export function validActionNote(note: unknown): note is string {
  return typeof note === 'string' && validText(note) && Array.from(note).length <= 2000;
}

export function canAppend(previous: ActionEvent, version: Version, disposition: Disposition) {
  return previous.disposition === 'deferred' && disposition !== 'deferred' && sameVersion(previous, version);
}

export function lastAction(history: ActionHistory) {
  return history[history.length - 1];
}

// API の秒未満は最大6桁。日付全体をマイクロ秒の数値にすると、遠い年で精度が落ちる。
export function actionTime(stamp: string) {
  const fraction = stamp.match(/\.(\d+)/)?.[1] ?? '';
  return {
    second: Date.parse(stamp.replace(/\.\d+/, '')),
    micros: Number(fraction.padEnd(6, '0')),
  };
}

// 端末時計が示せる最初の「期日以降」のミリ秒を、表示と更新予約で共有する。
export function deadlineTime(stamp: string) {
  const { second, micros } = actionTime(stamp.toUpperCase());
  return second + Math.ceil(micros / 1000);
}

export function reviewTime(history: ActionHistory) {
  const stamp = lastAction(history).review_at;
  return stamp === null ? Infinity : deadlineTime(stamp);
}

export function isDue(history: ActionHistory, now: number) {
  return reviewTime(history) <= now;
}

export const outcomeStatuses = {
  not_collected: '未取得', failed: '取得失敗', missing: '欠測', provisional: '暫定', final: '確定',
};

export function outcomeStatus(outcome: Outcome): keyof typeof outcomeStatuses {
  return outcome.observation_status === 'observed' ? outcome.finality : outcome.observation_status;
}

export function implementationOutcomes(history: readonly Outcome[], implementationId: string) {
  const outcomes = history.filter(item => item.implementation_id === implementationId);
  const latest = new Map<string, Outcome>();
  for (const item of outcomes) {
    const previous = latest.get(item.outcome_id);
    if (!previous || item.revision > previous.revision) latest.set(item.outcome_id, item);
  }
  return { outcomes, latest };
}

export function outcomeCorrection(previous: Outcome, latest: Outcome | undefined) {
  if (!latest || previous.revision >= latest.revision || previous.implementation_id !== latest.implementation_id
    || previous.outcome_id !== latest.outcome_id) return;

  // 読取の検証済み履歴では、同じ観測 ID の実施・指標・期間は訂正しても変わらない。
  const before = outcomeStatus(previous);
  const after = outcomeStatus(latest);
  const delta = previous.observation_status === 'observed' && previous.finality === 'final'
    && latest.observation_status === 'observed' && latest.finality === 'final'
    ? latest.value - previous.value : null;
  return {
    latest, before, after, delta,
    changes: {
      status: before !== after,
      count: previous.value !== latest.value,
      source: previous.source_id !== latest.source_id || previous.source_revision !== latest.source_revision,
      note: previous.note !== latest.note,
    },
  };
}

export function dueActions(histories: readonly ActionHistory[], outcomes: readonly Outcome[], now: number) {
  const due: {
    event: Exclude<ActionEvent, { disposition: 'rejected' }>;
    results: Partial<Record<keyof typeof outcomeStatuses, number>>;
  }[] = [];
  for (const history of histories) {
    const event = lastAction(history);
    if (event.disposition === 'rejected' || !isDue(history, now)) continue;
    const results: Partial<Record<keyof typeof outcomeStatuses, number>> = {};
    if (event.disposition === 'accepted' && event.implementation_id) {
      const { latest } = implementationOutcomes(outcomes, event.implementation_id);
      for (const item of latest.values()) {
        const status = outcomeStatus(item);
        results[status] = (results[status] ?? 0) + 1;
      }
    }
    due.push({ event, results });
  }
  return due.sort((left, right) => compareTime(left.event.review_at, right.event.review_at));
}

export function dueActionsForWork(work: Pick<SheetWork, 'drafts' | 'outcomes'>, now: number) {
  return dueActions(work.drafts.flatMap(draft => draft.actions), work.outcomes, now);
}

export function dueActionGroups(due: ReturnType<typeof dueActions>) {
  const accepted = due.filter(({ event }) => event.disposition === 'accepted');
  return {
    all: due,
    deferred: due.filter(({ event }) => event.disposition === 'deferred'),
    accepted,
    unrecorded: accepted.filter(({ results }) => Object.keys(results).length === 0),
    unconfirmed: accepted.filter(({ results }) => Object.keys(results).some(status => status !== 'final')),
  };
}

export function actionTimeLabel(clock: Intl.DateTimeFormat, stamp: string) {
  const { second, micros } = actionTime(stamp);
  // UTC の最小年は、端末の時差により現地の日付が紀元前になることがある。
  const display = new Date(second).getUTCFullYear() === 1
    ? actionClock(clock.resolvedOptions().timeZone, true) : clock;
  if (!micros) return display.format(second);
  const fraction = String(micros).padStart(6, '0').replace(/0+$/, '');
  return display.formatToParts(second).map(part =>
    part.type === 'second' ? part.value + '.' + fraction : part.value).join('');
}

// 時刻が重なる夏時間の終了日でも、同じ現地時刻に見える二つの記録を区別する。
export function actionClock(timeZone?: string, showEra = false) {
  return new Intl.DateTimeFormat('ja-JP', {
    calendar: 'gregory', era: showEra ? 'short' : undefined,
    timeZone, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', timeZoneName: 'longOffset',
  });
}

export interface ActionEdit {
  timeZone: string;
  disposition: Disposition;
  note: string;
  performed: string;
  deadline: string;
  review: string;
}

export function startAction(target: string, timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone): ActionEdit {
  return { timeZone, disposition: target === 'new' ? 'deferred' : 'accepted', note: '', performed: '', deadline: '', review: '' };
}

// API の review_at は、判断に応じて別の入力欄から作る。
export function reviewField(disposition: Disposition) {
  return disposition === 'deferred' ? 'deadline' : 'review';
}

// 資料の日時は記載されたオフセットで年と暦日を検査する。
export function sourceTime(value: unknown): value is string {
  if (typeof value !== 'string'
    || !/^\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,6})?(?:Z|[+-](?:(?:0\d|1[0-3]):[0-5]\d|14:00))$/.test(value)
    || value.startsWith('0000-') || value.endsWith('-00:00') || !Number.isFinite(actionTime(value).second)) return false;
  const day = value.slice(0, 10);
  return new Date(day).toISOString().startsWith(day);
}

// 施策の履歴は UTC に直した年も範囲内に限る。
export function timestamp(value: unknown): value is string {
  return sourceTime(value) && readableYear(new Date(actionTime(value).second));
}

export function compareTime(left: string, right: string) {
  const a = actionTime(left.toUpperCase());
  const b = actionTime(right.toUpperCase());
  return a.second - b.second || a.micros - b.micros;
}

export function readableYear(date: Date) {
  const year = date.getUTCFullYear();
  return year >= 1 && year <= 9999;
}

// datetime-local の入力は端末の現地時刻。夏時間の切替などで別の時刻に繰り上がる入力は保存しない。
function localInstant(input: string) {
  if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d$/.test(input)) return;
  const date = new Date(input);
  if (input.startsWith('0000-') || !readableYear(date)) return;
  const [year, month, day, hour, minute] = input.split(/[-T:]/).map(Number);
  if (date.getFullYear() !== year || date.getMonth() + 1 !== month || date.getDate() !== day
    || date.getHours() !== hour || date.getMinutes() !== minute) return;
  return date;
}

function decision(edit: ActionEdit, now: number): Decision | string {
  const { disposition, note } = edit;
  if (!validActionNote(note)) return '施策と判断の理由を2,000文字以内で入力してください。';
  if (disposition === 'rejected') return { disposition, note, performed_at: null, review_at: null };
  if (edit.timeZone !== Intl.DateTimeFormat().resolvedOptions().timeZone) {
    return '端末のタイムゾーンが変わりました。日時を確認してください。';
  }
  const review = localInstant(edit[reviewField(disposition)]);
  if (!review) return '確認する日時を入力してください。';
  const review_at = review.toISOString();
  if (disposition === 'deferred') return { disposition, note, performed_at: null, review_at };
  const performed = localInstant(edit.performed);
  if (!performed || performed.getTime() > now) return '実施日時は現在までの日時を入力してください。';
  if (performed >= review) return '効果確認の期日は実施日時より後にしてください。';
  return { disposition, note, performed_at: performed.toISOString(), review_at };
}

export function buildAction(work: SheetWork, version: Version, target: string, edit: ActionEdit, now: number): RecordAction | string {
  const saved = work.drafts.find(item => sameVersion(item, version));
  if (!work.canRecordAction || !saved) return 'この版に施策を記録できません。';
  if (target !== 'new') {
    const history = saved.actions.find(item => lastAction(item).action_id === target);
    if (!history || !canAppend(lastAction(history), version, edit.disposition)) return '保留中の施策を選び直してください。';
  }
  const result = decision(edit, now);
  if (typeof result === 'string') return result;
  return {
    operation: 'record_action', scope: work.scope, request_id: crypto.randomUUID(), ...versionRef(saved),
    action_id: target === 'new' ? crypto.randomUUID() : target, ...result,
  };
}

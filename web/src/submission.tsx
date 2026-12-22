import { useLayoutEffect, useRef, useState } from 'react';
import type { RecordOutcome } from './outcomes.ts';
import { ApiError, recordOutcome, recordAction, recordContact, saveDraft } from './api.ts';
import type { RecordAction } from './actions.ts';
import type { Change, Version } from './contract.ts';
import type { SheetSave, SheetWork } from './sheet.ts';

export interface Connection {
  token: string;
  activity: 'refreshing' | 'unavailable' | undefined;
  reload: () => Promise<unknown>;
}

type Write = Change | SheetSave | RecordAction | RecordOutcome;
type Notice = { text: string; error: boolean; action: boolean; checkTime?: 'action' | 'outcome' };

// 保存と手動の再取得を直列化する。結果不明時に送れるのは元の要求だけ。
export function useSubmission({ token, activity, reload }: Connection, onSaved: (version: Version) => void, onRecorded: (operation: 'record_contact' | 'record_action' | 'record_outcome') => void, access?: Pick<SheetWork, 'canRecordAction' | 'canRecordOutcome'>) {
  const inFlight = useRef(false);
  const [busy, setBusy] = useState(false);
  const [retry, setRetry] = useState<Write | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);

  const resumeAt = useRef<'refresh' | 'editor' | 'action-notice' | 'retry-write' | null>(null);

  // 読取中は内容を隠す。許可を再確認して操作できる状態になったときだけ位置を戻す。
  useLayoutEffect(() => {
    if (busy || activity || !resumeAt.current) return;
    const target = document.getElementById(resumeAt.current);
    resumeAt.current = null;
    if (document.activeElement === document.body) target?.focus();
  }, [busy, activity]);

  async function refresh() {
    if (inFlight.current || retry || activity === 'refreshing') return;
    inFlight.current = true;
    setBusy(true);
    setNotice(null);
    resumeAt.current = 'refresh';
    try {
      await reload();
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  async function submit(change: Write) {
    if (inFlight.current || activity || (retry && retry !== change)) return;
    const action = change.operation === 'record_action' || change.operation === 'record_outcome';
    inFlight.current = true;
    setBusy(true);
    setNotice(null);
    try {
      try {
        if (change.operation === 'save_draft') {
          const version = await saveDraft(token, change);
          onSaved(version);
          setNotice({ text: `下書きを保存しました · 第 ${version.revision} 版`, error: false, action });
        } else {
          if (change.operation === 'record_action') await recordAction(token, change);
          else if (change.operation === 'record_outcome') await recordOutcome(token, change);
          else await recordContact(token, change);
          onRecorded(change.operation);
          const text = {
            record_action: '施策を記録しました',
            record_outcome: '施策の結果を記録しました',
            record_contact: '接触結果を記録しました',
          }[change.operation];
          setNotice({ text, error: false, action });
        }
        setRetry(null);
      } catch (error) {
        if (!(error instanceof ApiError) || error.code === 'unavailable') {
          setRetry(change);
          setNotice({ text: '保存結果を確認できません。同じ内容で再試行できます。', error: true, action });
          if (action) resumeAt.current = 'retry-write';
          return;
        }
        setRetry(null);
        const text = {
          too_large: '入力が長すぎます。内容を短くして保存してください。',
          invalid_input: '入力を保存できませんでした。内容を確認してください。',
          conflict: '仕事が更新されています。最新の情報を読み込んでから編集してください。',
          denied: 'この操作は許可されていません。保存版と履歴を確認してください。',
        }[error.code];
        // 未来の実施日時や終了日時でも denied になる。再取得した許可に応じて入力の確認を促す。
        let checkTime: Notice['checkTime'];
        if (error.code === 'denied') {
          if (change.operation === 'record_action' && change.disposition === 'accepted') checkTime = 'action';
          if (change.operation === 'record_outcome' && change.expected_revision === 0) checkTime = 'outcome';
        }
        setNotice({ text, error: true, action, checkTime });
        if (action) resumeAt.current = 'action-notice';
        // 施策では資料の定義変更による拒否でも仕事全体が比較不能になり得る。
        if (!action && error.code !== 'denied') return;
      }
      resumeAt.current = action ? 'action-notice' : 'editor';
      // 書込と閲覧は別の許可。成功後と権限拒否後、施策の確定した失敗後に再確認。
      await reload();
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  let noticeMessage = notice?.text;
  if (notice?.checkTime === 'action' && access?.canRecordAction) {
    noticeMessage = '施策を記録できませんでした。実施日時がサーバーの現在時刻より先になっていないか、端末の時計と保存版を確認してください。';
  }
  if (notice?.checkTime === 'outcome' && access?.canRecordOutcome) {
    noticeMessage = '結果を記録できませんでした。観測の終了日時と時差を確認し、サーバーの現在時刻より先なら期間が終わってから記録してください。';
  }

  const message = notice && <div className={notice.error ? 'notice error' : 'notice'} role={notice.error ? 'alert' : 'status'}
    id={notice.action ? 'action-notice' : undefined} tabIndex={-1}>
    {noticeMessage}
    {retry && <button id="retry-write" className="button secondary" type="button" disabled={busy} onClick={() => void submit(retry)}>
      同じ内容で再試行
    </button>}
  </div>;

  return { submit, refresh, frozen: busy || !!retry || !!activity, message, actionNotice: notice?.action, clearNotice: () => setNotice(null) };
}

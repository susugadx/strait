import { useId, useLayoutEffect, useRef, useState } from 'react';
import { readWork } from './api.ts';
import { useReadFailure } from './read-access.ts';
import type { Purpose, SavedDraft, Scope, Version, Work } from './contract.ts';
import { selectManuscript, type Manuscript } from './manuscript.ts';
import { selectOffer, type Offer } from './offer.ts';
import { kinds, versionRef, type SheetVersion, type SheetWork } from './sheet.ts';
import './manuscript-panel.css';

type Output = Manuscript | Offer;

interface OutputActions {
  token: string;
  frozen: boolean;
  onCheck: () => void;
  onMismatch: () => Promise<void>;
}

interface PanelProps extends OutputActions {
  scope: Scope<Purpose>;
  version: Version;
  shown: Output | undefined;
  readSelected: (signal: AbortSignal) => Promise<Output | undefined>;
}

const messages = {
  idle: '',
  checking: '閲覧許可と保存版を確認しています…',
  saving: 'ブラウザーのダウンロード履歴で保存結果を確認してください。',
  saveFailed: '保存を開始できませんでした。ブラウザーの設定を確認してください。',
  copied: '本文をコピーしました。',
  copyFailed: '自動でコピーできませんでした。下の本文を選んで手動でコピーしてください。',
  stopped: '',
};

function download(markdown: string, kind: Exclude<Output['kind'], 'social'>) {
  const link = document.createElement('a');
  const url = URL.createObjectURL(new Blob([markdown], { type: 'text/markdown;charset=utf-8' }));
  try {
    link.href = url;
    link.download = 'strait-' + kind + '.md';
    link.click();
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}

async function copyBody(verified: Promise<Output | undefined>, signal: AbortSignal) {
  try {
    const clipboard = navigator.clipboard;
    if (typeof ClipboardItem === 'function' && typeof clipboard?.write === 'function') {
      // クリック中に書き込みを開始し、照合が済むまで本文を渡さない。
      const text = verified.then(checked => {
        if (!checked || checked.kind === 'site' || signal.aborted) throw new Error('コピーを中止しました');
        return new Blob([checked.body], { type: 'text/plain' });
      });
      // ブラウザーが本文を取得する前に書き込みを拒否する場合もある。
      void text.catch(() => undefined);
      await clipboard.write([new ClipboardItem({ 'text/plain': text })]);
    } else {
      const checked = await verified;
      if (!checked || checked.kind === 'site' || signal.aborted) return false;
      await clipboard.writeText(checked.body);
    }
    return true;
  } catch {
    return false;
  }
}

export function ManuscriptPanel({ work, saved, ...actions }: OutputActions & { work: SheetWork; saved: SheetVersion }) {
  const { scope } = work;
  const version = versionRef(saved);
  return <OutputPanel {...actions} scope={scope} version={version}
    shown={selectManuscript(work, scope, version)}
    readSelected={async signal => selectManuscript(await readWork(actions.token, scope, signal), scope, version)} />;
}

export function SalesPanel({ work, saved, ...actions }: OutputActions & { work: Work; saved: SavedDraft }) {
  const { scope } = work;
  const version = versionRef(saved);
  return <OutputPanel {...actions} scope={scope} version={version}
    shown={selectOffer(work, scope, version)}
    readSelected={async signal => selectOffer(await readWork(actions.token, scope, signal), scope, version)} />;
}

function OutputPanel({ token, scope, version, shown, readSelected, frozen, onCheck, onMismatch }: PanelProps) {
  const readFailed = useReadFailure();
  const headingId = useId();
  const previewId = useId();
  const bodyId = useId();
  const manual = useRef<HTMLPreElement>(null);
  const [preview, setPreview] = useState<Output>();
  const [status, setStatus] = useState<keyof typeof messages>('idle');
  const active = useRef<AbortController | null>(null);
  const { business_id, work_id, purpose } = scope;
  const signature = JSON.stringify(shown);

  // 選択・接続・出力内容が変わったときに、前の照合結果と処理を破棄する。
  useLayoutEffect(() => {
    setPreview(undefined);
    setStatus('idle');
    return () => {
      active.current?.abort();
      active.current = null;
    };
  }, [frozen, token, business_id, work_id, purpose, version.artifact_id, version.revision, signature]);

  async function check(operation: 'preview' | 'save' | 'copy') {
    const expected = operation === 'preview' ? shown : preview;
    if (frozen || active.current || !expected || status === 'stopped') return;

    const request = new AbortController();
    active.current = request;
    onCheck();
    setStatus('checking');
    try {
      const verified = readSelected(request.signal).then(selected => {
        // 選択した保存版から固定順で作った全項目を照合する。
        return selected && JSON.stringify(selected) === JSON.stringify(expected) ? selected : undefined;
      }).catch(readFailed);
      const copying = operation === 'copy' ? copyBody(verified, request.signal) : undefined;
      const checked = await verified;
      if (request.signal.aborted) return;
      if (!checked) {
        setPreview(undefined);
        setStatus('stopped');
        await onMismatch().catch(() => undefined);
        return;
      }

      if (operation === 'preview') {
        setPreview(checked);
        setStatus('idle');
      } else if (operation === 'save' && checked.kind !== 'social') {
        try {
          download(checked.markdown, checked.kind);
          setStatus('saving');
        } catch {
          setStatus('saveFailed');
        }
      } else if (copying) {
        const copied = await copying;
        if (!request.signal.aborted) setStatus(copied ? 'copied' : 'copyFailed');
      }
    } finally {
      if (active.current === request) active.current = null;
    }
  }

  if (!shown || frozen || status === 'stopped') return null;
  const busy = status === 'checking';
  const sales = shown.kind === 'proposal';
  const testId = sales ? 'offer' : 'manuscript';
  return <section className="panel manuscript-panel" aria-labelledby={headingId}>
    <div className="panel-heading">
      <div>
        <h2 id={headingId}>{sales ? '提案と初回連絡文' : '原稿の出力'}</h2>
        <p>{sales ? '' : kinds[shown.kind] + ' · '}第 {shown.revision} 版</p>
      </div>
      <span className="pill">社内用</span>
    </div>
    <p>編集中の内容を出力するには、先に下書きを保存してください。{sales && 'この画面からは送信しません。'}</p>
    <div className="manuscript-actions">
      <button type="button" className="button secondary" data-testid={testId + '-preview'}
        aria-expanded={!!preview} aria-controls={previewId} disabled={busy && (!sales || !preview)}
        onClick={() => {
          if (preview) {
            active.current?.abort();
            active.current = null;
            setPreview(undefined);
            setStatus('idle');
          } else {
            void check('preview');
          }
        }}>
        {preview ? 'プレビューを閉じる' : 'プレビューを開く'}
      </button>
    </div>
    <div id={previewId} className="manuscript-preview" hidden={!preview}>
      {preview && <>
        <h3>{preview.kind === 'social' ? '投稿本文' : 'Markdownの内容'}</h3>
        <pre className="manuscript-text" data-testid={testId + '-content'} tabIndex={0}>{preview.markdown ?? preview.body}</pre>
        {preview.kind === 'proposal' && <>
          <h3>初回連絡文</h3>
          <pre className="manuscript-text" data-testid="offer-outreach" tabIndex={0}>{preview.body}</pre>
        </>}
        <div className="manuscript-actions">
          {preview.kind !== 'social' && <button type="button" className="button primary" data-testid={testId + '-save'}
            disabled={busy} onClick={() => void check('save')}>Markdownを保存</button>}
          {preview.kind !== 'site' && <button type="button" className="button secondary" data-testid={testId + '-copy'}
            disabled={busy} onClick={() => void check('copy')}>
            {sales ? '初回連絡文をコピー' : '本文をコピー'}
          </button>}
        </div>
      </>}
    </div>
    <p className="manuscript-status" role="status">{messages[status]}</p>
    {preview && status === 'copyFailed' && <div className="manuscript-manual">
      <h3 id={bodyId}>コピーする本文</h3>
      <button type="button" className="button secondary" onClick={() => {
        const body = manual.current;
        const text = body?.firstElementChild;
        if (!body || !text) return;
        body.focus();
        window.getSelection()?.selectAllChildren(text);
      }}>本文を全選択</button>
      <pre ref={manual} className="manuscript-text" role="region" aria-labelledby={bodyId}
        tabIndex={0}>
        {/* 本文末の改行も描画させる。補助の改行は選択範囲の外に置く。 */}
        <span>{preview.body}</span>{preview.body.endsWith('\n') && <br aria-hidden="true" />}
      </pre>
    </div>}
  </section>;
}

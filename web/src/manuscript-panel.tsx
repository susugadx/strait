import { useId, useLayoutEffect, useRef, useState } from 'react';
import { readWork } from './api.ts';
import { selectManuscript, type Manuscript } from './manuscript.ts';
import { kinds, versionRef, type SheetVersion, type SheetWork } from './sheet.ts';
import './manuscript-panel.css';

interface Props {
  token: string;
  work: SheetWork;
  saved: SheetVersion;
  frozen: boolean;
  onCheck: () => void;
  onMismatch: () => Promise<void>;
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

function download(markdown: string, kind: 'article' | 'site') {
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

async function copyBody(verified: Promise<Manuscript | undefined>, signal: AbortSignal) {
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

export function ManuscriptPanel({ token, work, saved, frozen, onCheck, onMismatch }: Props) {
  const headingId = useId();
  const previewId = useId();
  const bodyId = useId();
  const manual = useRef<HTMLPreElement>(null);
  const [preview, setPreview] = useState<Manuscript>();
  const [status, setStatus] = useState<keyof typeof messages>('idle');
  const active = useRef<AbortController | null>(null);
  const version = versionRef(saved);
  const { business_id, work_id, purpose } = work.scope;
  const shown = selectManuscript(work, work.scope, version);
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
      const verified = readWork(token, work.scope, request.signal).then(latest => {
        const selected = selectManuscript(latest, work.scope, version);
        // 選択した保存版から固定順で作った全項目を照合する。
        return selected && JSON.stringify(selected) === JSON.stringify(expected) ? selected : undefined;
      }).catch(() => undefined);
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
  return <section className="panel manuscript-panel" aria-labelledby={headingId}>
    <div className="panel-heading">
      <div>
        <h2 id={headingId}>原稿の出力</h2>
        <p>{kinds[shown.kind]} · 第 {shown.revision} 版</p>
      </div>
      <span className="pill">社内用</span>
    </div>
    <p>編集中の内容を出力するには、先に下書きを保存してください。</p>
    <div className="manuscript-actions">
      <button type="button" className="button secondary" data-testid="manuscript-preview"
        aria-expanded={!!preview} aria-controls={previewId} disabled={busy}
        onClick={() => {
          if (preview) {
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
        <pre className="manuscript-text" data-testid="manuscript-content" tabIndex={0}>{preview.markdown ?? preview.body}</pre>
        <div className="manuscript-actions">
          {preview.kind !== 'social' && <button type="button" className="button primary" data-testid="manuscript-save"
            disabled={busy} onClick={() => void check('save')}>Markdownを保存</button>}
          {preview.kind !== 'site' && <button type="button" className="button secondary" data-testid="manuscript-copy"
            disabled={busy} onClick={() => void check('copy')}>本文をコピー</button>}
        </div>
      </>}
    </div>
    <p className="manuscript-status" role="status">{messages[status]}</p>
    {preview && status === 'copyFailed' && <div className="manuscript-manual">
      <h3 id={bodyId}>コピーする本文</h3>
      <button type="button" className="button secondary" onClick={() => {
        const body = manual.current;
        if (!body) return;
        body.focus();
        window.getSelection()?.selectAllChildren(body);
      }}>本文を全選択</button>
      <pre ref={manual} className="manuscript-text" role="region" aria-labelledby={bodyId}
        tabIndex={0}>{preview.body}</pre>
    </div>}
  </section>;
}

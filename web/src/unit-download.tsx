import { useId, useLayoutEffect, useRef, useState } from 'react';
import { readWork } from './api.ts';
import { useReadFailure } from './read-access.ts';
import type { Version } from './contract.ts';
import type { SheetWork } from './sheet.ts';
import { unitCsv } from './unit-export.ts';
import './unit-download.css';

interface Props {
  work: SheetWork;
  version?: Version;
  token: string;
  frozen: boolean;
  onCheck: () => void;
  onMismatch: () => Promise<void>;
}

const messages = {
  idle: '',
  checking: '閲覧許可と資料を確認しています…',
  started: 'ブラウザーのダウンロード履歴で保存結果を確認してください。',
  failed: '保存を開始できませんでした。ブラウザーの設定を確認してください。',
};

export function UnitDownload({ work, version, token, frozen, onCheck, onMismatch }: Props) {
  const readFailed = useReadFailure();
  const labelId = useId();
  const [status, setStatus] = useState<keyof typeof messages>('idle');
  const active = useRef<AbortController | null>(null);
  const shown = unitCsv(work, version);

  // 親が対象ごとに再マウントする。画面が凍結された場合や表示内容が変わった場合も中止する。
  useLayoutEffect(() => {
    setStatus('idle');
    return () => {
      active.current?.abort();
      active.current = null;
    };
  }, [frozen, shown, token]);

  async function save() {
    if (frozen || shown === undefined || active.current) return;
    const request = new AbortController();
    active.current = request;
    onCheck();
    setStatus('checking');

    try {
      const current = await readWork(token, work.scope, request.signal).catch(readFailed);
      if (request.signal.aborted) return;
      if (!current || unitCsv(current, version) !== shown) {
        await onMismatch().catch(() => undefined);
        return;
      }

      const link = document.createElement('a');
      const url = URL.createObjectURL(new Blob([shown], { type: 'text/csv;charset=utf-8' }));
      try {
        link.href = url;
        link.download = 'strait-unit-cost.csv';
        link.click();
        setStatus('started');
      } finally {
        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
    } catch {
      if (!request.signal.aborted) setStatus('failed');
    } finally {
      if (active.current === request) active.current = null;
    }
  }

  return <div className="unit-download">
    <p>社内比較用です。保存ごとに閲覧許可を確認します。確認後に許可が取り消されても、その保存は完了する場合があります。保存したファイルは端末に残ります。</p>
    <div className="unit-download-action">
      <p id={labelId}>{version ? `報告 第 ${version.revision} 版の保存時の資料` : '最新の資料'}</p>
      <button type="button" className="button secondary" data-testid="unit-download" aria-describedby={labelId}
        disabled={frozen || shown === undefined || status === 'checking'} onClick={() => void save()}>
        単価CSVを保存
      </button>
    </div>
    <p className="unit-download-status" role="status">{shown === undefined
      ? '出力条件を満たさないため、単価CSVの保存を保留しました。'
      : messages[status]}</p>
  </div>;
}

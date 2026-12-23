import { createContext, useContext } from 'react';
import { flushSync } from 'react-dom';
import { ApiError } from './api.ts';

export const ReadDenied = createContext<(() => void) | null>(null);

// 仕事を再読して照合する操作だけで使う。保存や追記の拒否は閲覧の可否を示さない。
export function useReadFailure() {
  const deny = useContext(ReadDenied);
  if (!deny) throw new Error('閲覧許可の確認先がありません');
  return (error: unknown): undefined => {
    if (error instanceof ApiError && error.code === 'denied') {
      // 既に取り消した照合でも拒否は有効。他の出力が再開する前に画面を外し、処理を中止する。
      flushSync(deny);
    }
    return undefined;
  };
}

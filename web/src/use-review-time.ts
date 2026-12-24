import { useEffect, useState } from 'react';

// 一覧と選択中の履歴で同じ時刻を使う。表示の更新にサーバーへの再照会は不要。
export function useReviewTime(deadlines: readonly number[]) {
  const [tick, refresh] = useState(0);
  const now = Date.now();
  let hasDeadline = false;
  let next = Infinity;
  for (const due of deadlines) {
    if (!Number.isFinite(due)) continue;
    hasDeadline = true;
    if (due > now && due < next) next = due;
  }
  useEffect(() => {
    // スリープや時計の変更中にはタイマーと現地時刻がずれることがある。
    const resume = () => {
      if (!document.hidden) refresh(tick => tick + 1);
    };
    document.addEventListener('visibilitychange', resume);
    window.addEventListener('focus', resume);
    return () => {
      document.removeEventListener('visibilitychange', resume);
      window.removeEventListener('focus', resume);
    };
  }, []);
  useEffect(() => {
    if (!hasDeadline || document.hidden) return;
    // 直近の期日を優先し、すべて到来済みでも時計の巻き戻しを確認する。
    const delay = Math.min(60_000, Math.max(0, next - Date.now()));
    const timer = window.setTimeout(() => refresh(value => value + 1), delay);
    return () => window.clearTimeout(timer);
  }, [hasDeadline, next, now, tick]);
  return now;
}

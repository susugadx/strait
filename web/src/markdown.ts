import type { Evidence } from './contract.ts';

export function section(heading: string, content: string) {
  // 入力に含まれるどのバッククォート列より長くし、本文をそのままコードブロックに収める。
  let length = 3;
  for (const [run] of content.matchAll(/`+/g)) {
    length = Math.max(length, run.length + 1);
  }
  const fence = '`'.repeat(length);
  return ['## ' + heading, '', fence, content, fence].join('\n');
}

export function citation({ source, acquired_at, period }: Evidence) {
  const lines = [
    '出典ID: ' + source.source_id,
    '版: ' + source.revision,
    '取得日時: ' + acquired_at,
  ];
  if (period) {
    lines.push(
      '期間開始: ' + period.start_at,
      '期間終了: ' + period.end_at,
      'UTCオフセット: ' + period.time_zone,
    );
  }
  return lines.join('\n');
}

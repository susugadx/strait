import type { Evidence, Scope, SourceVersion, Version } from './contract.ts';
import { sameVersion } from './model.ts';
import { kinds, sameSources, versionRef, type SheetPurpose, type SheetWork } from './sheet.ts';

export type Manuscript = { revision: number; artifactId: string; body: string } & (
  | { kind: 'article' | 'site'; markdown: string }
  | { kind: 'social'; article: Version; sources: SourceVersion[]; markdown?: never }
);

function savedVersion(work: SheetWork, version: Version) {
  const matches = work.drafts.filter(item => sameVersion(item, version));
  return matches.length === 1 ? matches[0] : undefined;
}

function section(heading: string, content: string) {
  // 入力に含まれるどのバッククォート列より長くし、本文をそのままコードブロックに収める。
  let length = 3;
  for (const [run] of content.matchAll(/`+/g)) {
    length = Math.max(length, run.length + 1);
  }
  const fence = '`'.repeat(length);
  return ['## ' + heading, '', fence, content, fence].join('\n');
}

function citation({ source, acquired_at, period }: Evidence) {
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

export function selectManuscript(work: SheetWork, scope: Scope<SheetPurpose>, version: Version): Manuscript | undefined {
  if (scope.purpose !== 'acquisition' || work.scope.purpose !== scope.purpose
    || work.scope.business_id !== scope.business_id || work.scope.work_id !== scope.work_id) return;

  const saved = savedVersion(work, version);
  if (!saved) return;
  const { draft, references } = saved;
  if (!('kind' in draft) || references.comparison !== null || !sameSources(draft.source_versions, references.evidence)) return;

  const { kind, body } = draft;
  const selected = { revision: saved.revision, artifactId: saved.artifact_id, body };
  if (kind !== 'article') {
    const article = savedVersion(work, draft.article)?.draft;
    if (!article || !('kind' in article) || article.kind !== 'article') return;
    if (kind === 'social') {
      // 派生元と引用は再照合にだけ使い、プレビューやコピーには本文だけを渡す。
      const sources = draft.source_versions.map(({ source_id, revision }) => ({ source_id, revision }));
      return { ...selected, kind, article: versionRef(draft.article), sources };
    }
  }

  const detail = draft.kind === 'article'
    ? [section('見出し', draft.headline), section('本文', body)]
    : [
      section('元記事', ['原稿ID: ' + draft.article.artifact_id, '版: ' + draft.article.revision].join('\n')),
      section('修正内容', body),
    ];
  const markdown = [
    '# 社内用原稿',
    section('保存版', ['種別: ' + kinds[kind], '原稿ID: ' + selected.artifactId, '版: ' + selected.revision].join('\n')),
    ...detail,
    section('確認する指標', draft.metric),
    section('引用した出典', references.evidence.map(citation).join('\n\n')),
  ].join('\n\n') + '\n';
  return { ...selected, kind, markdown };
}

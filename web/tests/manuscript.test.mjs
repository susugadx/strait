import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { selectManuscript } from '../src/manuscript.ts';
import { parseSheet } from '../src/read-sheet.ts';
import { resolveSheet } from '../src/sheet.ts';

function fixture(path) {
  return JSON.parse(readFileSync(new URL('../../crates/strait-contract/tests/fixtures/' + path + '.json', import.meta.url), 'utf8'));
}

const scope = { ...fixture('read_work.response').result.scope, purpose: 'acquisition' };
const article = fixture('acquisition/article');
const site = fixture('acquisition/site');
const social = fixture('acquisition/social');
const first = site.article;
const revised = { ...first, revision: 2 };
const siteVersion = { artifact_id: '00000000-0000-4000-8000-000000000062', revision: 1 };
const socialVersion = { artifact_id: '00000000-0000-4000-8000-000000000063', revision: 1 };
const memoId = article.source_versions[0].source_id;
const secondMemoId = '00000000-0000-4000-8000-000000000052';
const fence = '```';

function memo(source_id, revision, period = null) {
  return {
    content: '内部メモの本文',
    evidence: {
      source: { source_id, revision },
      acquired_at: revision === 1 ? '2026-12-19T09:00:00+09:00' : '2026-12-20T09:00:00+09:00',
      period,
      locator: '内部メモの所在',
      usage_terms: '内部メモの利用条件',
      published_at: '2026-12-18T09:00:00+09:00',
    },
  };
}

const period = {
  start_at: '2026-12-01T00:00:00+09:00',
  end_at: '2026-12-08T00:00:00+09:00',
  time_zone: '+09:00',
};

function saved(version, draft, sources) {
  return {
    ...version,
    draft: { ...draft, source_versions: sources.map(item => item.evidence.source) },
    cited_sources: sources.map(item => item.evidence),
    cited_content: sources.map(item => item.content),
    comparison: null,
  };
}

function parsed(oldArticle = article, oldSocial = social, socialSource = memo(memoId, 1)) {
  const past = [memo(secondMemoId, 1, period), memo(memoId, 1)];
  const current = [memo(memoId, 2), memo(secondMemoId, 2)];
  const work = parseSheet(scope, {
    objective: '非公開の仕事目的',
    comparison: null,
    sources: current,
    previous_sources: past,
    can_record_action: true,
    actions: [{
      ...first, action_id: '00000000-0000-4000-8000-000000000071', disposition: 'deferred',
      note: '非公開の施策記録', recorded_at: '2026-12-20T00:00:00Z', review_at: '2026-12-21T00:00:00Z',
      performed_at: null, implementation_id: null,
    }],
    drafts: [
      saved(revised, { ...article, headline: '改訂版の見出し', body: '改訂版の本文' }, current),
      saved(first, oldArticle, past),
      saved(siteVersion, site, [past[0]]),
      saved(socialVersion, oldSocial, [socialSource]),
    ],
  });
  assert.ok(work);
  return work;
}

test('記事は選択した保存版の見出し・本文・指標と当時の出典だけを引用順で出力する', () => {
  const work = parsed();
  const result = selectManuscript(work, scope, first);
  assert.deepEqual(result, {
    kind: 'article', artifactId: first.artifact_id, revision: 1, body: article.body,
    markdown: [
      '# 社内用原稿', '',
      '## 保存版', '', fence, '種別: 記事', '原稿ID: ' + first.artifact_id, '版: 1', fence, '',
      '## 見出し', '', fence, article.headline, fence, '',
      '## 本文', '', fence, article.body, fence, '',
      '## 確認する指標', '', fence, article.metric, fence, '',
      '## 引用した出典', '', fence,
      '出典ID: ' + secondMemoId, '版: 1', '取得日時: 2026-12-19T09:00:00+09:00',
      '期間開始: ' + period.start_at, '期間終了: ' + period.end_at, 'UTCオフセット: +09:00', '',
      '出典ID: ' + memoId, '版: 1', '取得日時: 2026-12-19T09:00:00+09:00', fence, '',
    ].join('\n'),
  });
  const changed = selectManuscript(work, scope, revised);
  assert.equal(changed.body, '改訂版の本文');
  assert.match(changed.markdown, /版: 2\n取得日時: 2026-12-20T09:00:00\+09:00/);

  const edit = { refs: [work.latest.evidence[1].source], text: { body: '未保存の入力' } };
  const editing = resolveSheet(work, revised, edit);
  assert.equal(editing.references.evidence[0].source.source_id, secondMemoId);
  assert.deepEqual(selectManuscript(work, scope, editing.saved), changed);
});

test('サイトは元記事の指定版と修正内容を出力し、SNSは保存済み本文と照合に使う参照版を返す', () => {
  const body = ' 投稿本文の先頭と末尾を保持する\r\n\r\n第2行  \n';
  const work = parsed(article, { ...social, body });
  const siteResult = selectManuscript(work, scope, siteVersion);
  assert.deepEqual(siteResult, {
    kind: 'site', artifactId: siteVersion.artifact_id, revision: 1, body: site.body,
    markdown: [
      '# 社内用原稿', '',
      '## 保存版', '', fence, '種別: サイト修正案', '原稿ID: ' + siteVersion.artifact_id, '版: 1', fence, '',
      '## 元記事', '', fence, '原稿ID: ' + first.artifact_id, '版: 1', fence, '',
      '## 修正内容', '', fence, site.body, fence, '',
      '## 確認する指標', '', fence, site.metric, fence, '',
      '## 引用した出典', '', fence,
      '出典ID: ' + secondMemoId, '版: 1', '取得日時: 2026-12-19T09:00:00+09:00',
      '期間開始: ' + period.start_at, '期間終了: ' + period.end_at, 'UTCオフセット: +09:00', fence, '',
    ].join('\n'),
  });
  assert.deepEqual(selectManuscript(work, scope, socialVersion), {
    kind: 'social', artifactId: socialVersion.artifact_id, revision: 1, body,
    article: first, sources: [{ source_id: memoId, revision: 1 }],
  });
});

test('SNS本文が同じでも元記事や引用の版が異なる再読取は照合で区別する', () => {
  const expected = selectManuscript(parsed(), scope, socialVersion);
  assert.equal(expected.kind, 'social');
  for (const latest of [
    parsed(article, { ...social, article: revised }),
    parsed(article, social, memo(memoId, 2)),
    parsed(article, social, memo(secondMemoId, 1, period)),
  ]) {
    const changed = selectManuscript(latest, scope, socialVersion);
    assert.equal(changed.body, expected.body);
    assert.notEqual(JSON.stringify(changed), JSON.stringify(expected));
  }
});

test('見出し、本文、指標の改行とMarkdownに見える行をそのままコードフェンスに収める', () => {
  const headline = '# 下書き見出し\r\n\r\n```';
  const body = '\n本文\n\n   `````\r\n~~~~~~\n<strong>見本</strong>\n![図](https://example.invalid/)\n[例](https://example.invalid/)\n';
  const metric = '確認予定\r\n\r\n## 架空の指標\r\n````';
  const result = selectManuscript(parsed({ ...article, headline, body, metric }), scope, first);
  assert.equal(result.body, body);
  assert.ok(result.markdown.includes(['## 見出し', '', '````', headline, '````'].join('\n')));
  assert.ok(result.markdown.includes(['## 本文', '', '``````', body, '``````'].join('\n')));
  assert.ok(result.markdown.includes(['## 確認する指標', '', '`````', metric, '`````'].join('\n')));
});

test('仕事と目的、選択IDと版、選択の一意性が一致しない場合は出力しない', () => {
  const work = parsed();
  assert.ok(selectManuscript(work, scope, first));
  for (const other of [
    { ...scope, business_id: scope.work_id },
    { ...scope, work_id: scope.business_id },
    { ...scope, purpose: 'client_operations' },
  ]) {
    assert.equal(selectManuscript(work, other, first), undefined);
  }
  for (const different of [{ ...first, revision: 3 }, { ...first, artifact_id: scope.work_id }]) {
    assert.equal(selectManuscript(work, scope, different), undefined);
  }
  assert.equal(selectManuscript({ ...work, scope: { ...scope, purpose: 'client_operations' } }, scope, first), undefined);
  const savedArticle = work.drafts[1];
  assert.equal(selectManuscript({ ...work, drafts: [...work.drafts, savedArticle] }, scope, first), undefined);
});

test('保存時の出典版の欠落、順序変更、別の版との混在は出力を拒否する', () => {
  const work = parsed();
  const [newer, target, ...other] = work.drafts;
  const { evidence } = target.references;
  const { evidence: latest } = work.latest;
  assert.ok(selectManuscript(work, scope, first));
  assert.equal(evidence[1].source.source_id, latest[0].source.source_id);
  for (const changed of [[evidence[0]], [...evidence].reverse(), [evidence[0], latest[0]]]) {
    const mismatched = { ...target, references: { ...target.references, evidence: changed } };
    assert.equal(selectManuscript({ ...work, drafts: [newer, mismatched, ...other] }, scope, first), undefined);
  }
});

test('派生元は同じ仕事の指定記事版が一意にある場合だけ認める', () => {
  const work = parsed();
  const [newer, original, siteDraft, socialDraft] = work.drafts;
  for (const version of [siteVersion, socialVersion]) {
    assert.ok(selectManuscript(work, scope, version));
    for (const articles of [[], [original, original], [{ ...original, draft: siteDraft.draft }]]) {
      const drafts = [newer, ...articles, siteDraft, socialDraft];
      assert.equal(selectManuscript({ ...work, drafts }, scope, version), undefined);
    }
  }
});

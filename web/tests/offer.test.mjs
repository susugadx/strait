import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { selectOffer } from '../src/offer.ts';

const url = new URL('../../crates/strait-contract/tests/fixtures/read_work.response.json', import.meta.url);
const fixture = JSON.parse(readFileSync(url, 'utf8')).result;
const { scope } = fixture;
const { artifact_id, revision } = fixture.drafts[0];
const version = { artifact_id, revision };

function scenario() {
  const work = structuredClone(fixture);
  const [past, other] = work.candidates;
  const [saved] = work.drafts;
  past.in_comparison = false;
  // 比較中の同名候補と、保存版の宛先の他の出典を残す。
  other.name = past.name;
  past.evidence.push(other.evidence[0]);
  const latest = structuredClone(saved);
  latest.revision++;
  latest.draft.proposal = '後で改訂した提案';
  latest.draft.outreach = '後で改訂した連絡文';
  work.drafts.unshift(latest);
  return { work, saved, latest, past, other };
}

test('同名の比較中候補と改訂版があっても、選択した以前の保存版に戻る', () => {
  const { work, saved, latest, past, other } = scenario();
  const { source, acquired_at, locator, usage_terms } = saved.cited_sources[0];
  const offer = selectOffer(work, scope, version);
  const fence = '```';
  const markdown = [
    '# 社内用の営業提案', '',
    '## 保存版', '', fence, '原稿ID: ' + artifact_id, '版: ' + revision, fence, '',
    '## 宛先', '', fence, '宛先名: ' + past.name, '候補ID: ' + past.candidate_id, fence, '',
    '## 提案本文', '', fence, saved.draft.proposal, fence, '',
    '## 引用した出典', '', fence, '出典ID: ' + source.source_id, '版: ' + source.revision, '取得日時: ' + acquired_at, fence, '',
  ].join('\n');
  assert.deepEqual(offer, {
    kind: 'proposal', artifactId: artifact_id, revision, candidateId: past.candidate_id,
    name: past.name, markdown, body: saved.draft.outreach,
    refs: [[source.source_id, source.revision, acquired_at, null, null, null, null, locator, usage_terms]],
  });
  for (const excluded of [other.candidate_id, other.evidence[0].source.source_id, latest.draft.proposal,
    saved.draft.outreach, locator, usage_terms, work.period.start_at]) {
    assert.ok(!offer.markdown.includes(excluded));
  }
  const current = selectOffer(work, scope, latest);
  assert.equal(current.revision, latest.revision);
  assert.equal(current.body, latest.draft.outreach);
  assert.ok(current.markdown.includes(latest.draft.proposal));
});

test('Markdownに見える原文はコードフェンスで囲み、コピー用の連絡文は原文を保つ', () => {
  const { work, saved, past } = scenario();
  saved.draft.proposal = '  提案\r\n   `````\n[参考](https://example.invalid/)\n';
  saved.draft.outreach = '\n 初回連絡文\r\n```\n';
  past.name = '架空の店\n```';
  const offer = selectOffer(work, scope, version);
  assert.ok(offer.markdown.includes(['## 提案本文', '', '``````', saved.draft.proposal, '``````'].join('\n')));
  assert.ok(offer.markdown.includes(['## 宛先', '', '````', '宛先名: ' + past.name,
    '候補ID: ' + past.candidate_id, '````'].join('\n')));
  assert.equal(offer.body, saved.draft.outreach);
});

test('仕事・目的・原稿版と保存時の候補の対応が一意に決まらなければ取り出さない', () => {
  const { work, past, saved } = scenario();
  assert.ok(selectOffer(work, scope, version));
  for (const replacement of [{ ...scope, work_id: scope.business_id }, { ...scope, business_id: scope.work_id },
    { ...scope, purpose: 'acquisition' }]) {
    assert.equal(selectOffer(work, replacement, version), undefined);
    assert.equal(selectOffer({ ...work, scope: replacement }, scope, version), undefined);
  }
  for (const other of [{ ...version, revision: revision + 2 }, { ...version, artifact_id: scope.work_id }, undefined]) {
    assert.equal(selectOffer(work, scope, other), undefined);
  }
  assert.equal(selectOffer({ ...work, drafts: [...work.drafts, saved] }, scope, version), undefined);
  assert.equal(selectOffer({ ...work, candidates: [...work.candidates, past] }, scope, version), undefined);
  assert.equal(selectOffer({ ...work, candidates: work.candidates.slice(1) }, scope, version), undefined);
});

test('根拠の欠落・別版・別候補・重複・順序違いを拒否する', () => {
  for (const change of [
    ({ saved }) => { saved.cited_sources = []; },
    ({ saved }) => { saved.cited_sources[0].source.revision++; },
    ({ saved, other }) => { saved.cited_sources[0] = other.evidence[0]; },
    ({ past }) => { past.evidence.push(past.evidence[0]); },
    ({ saved }) => {
      saved.cited_sources.push(saved.cited_sources[0]);
      saved.draft.source_versions.push(saved.draft.source_versions[0]);
    },
    ({ saved, past }) => {
      saved.cited_sources.unshift(past.evidence[1]);
      saved.draft.source_versions.push(past.evidence[1].source);
    },
  ]) {
    const data = scenario();
    assert.ok(selectOffer(data.work, scope, version));
    change(data);
    assert.equal(selectOffer(data.work, scope, version), undefined);
  }
  const { work, saved, past } = scenario();
  saved.cited_sources.unshift(past.evidence[1]);
  saved.draft.source_versions.unshift(past.evidence[1].source);
  const offer = selectOffer(work, scope, version);
  assert.ok(offer.markdown.indexOf(past.evidence[1].source.source_id) < offer.markdown.indexOf(past.evidence[0].source.source_id));
});

test('出典固有の期間だけを出力し、元から根拠のない候補は引用なしと示す', () => {
  const { work, saved, past } = scenario();
  const period = { start_at: '2026-11-01T00:00:00Z', end_at: '2026-12-01T00:00:00.001Z', time_zone: '+00:00' };
  saved.cited_sources[0].period = structuredClone(period);
  assert.equal(selectOffer(work, scope, version), undefined);
  past.evidence[0].period = structuredClone(period);
  const offer = selectOffer(work, scope, version);
  assert.ok(offer.markdown.includes(`期間開始: ${period.start_at}\n期間終了: ${period.end_at}\nUTCオフセット: ${period.time_zone}`));
  assert.ok(!offer.markdown.includes(work.period.start_at));

  saved.cited_sources = [];
  saved.draft.source_versions = [];
  assert.equal(selectOffer(work, scope, version), undefined);
  past.evidence = [];
  const without = selectOffer(work, scope, version);
  assert.match(without.markdown, /引用なし/);
  assert.deepEqual(without.refs, []);
});

test('同版の取得日時や出典情報が変わると、食い違う応答を拒否し、揃った応答も以前と区別する', () => {
  for (const [field, value] of [
    ['acquired_at', '2026-12-15T10:00:00.000001+09:00'],
    ['published_at', '2026-12-12T13:00:00+09:00'],
    ['locator', 'https://example.invalid/updated'],
    ['usage_terms', '訂正後の利用条件'],
  ]) {
    const { work, saved, past } = scenario();
    const shown = selectOffer(work, scope, version);
    saved.cited_sources[0][field] = value;
    assert.equal(selectOffer(work, scope, version), undefined);
    past.evidence[0][field] = value;
    const reloaded = selectOffer(work, scope, version);
    assert.ok(reloaded);
    assert.notDeepEqual(reloaded.refs, shown.refs);
    assert.equal(reloaded.body, shown.body);
    if (field === 'acquired_at') assert.notEqual(reloaded.markdown, shown.markdown);
    else assert.equal(reloaded.markdown, shown.markdown);
  }
});

test('読取済みの形でも出力に関わる項目の欠落、不正値、実績の紐付けを拒否する', () => {
  for (const change of [
    ({ saved }) => { delete saved.draft; },
    ({ saved }) => { saved.draft.proposal = ' \n'; },
    ({ saved }) => { saved.draft.outreach = null; },
    ({ past }) => { past.name = '\0'; },
    ({ saved }) => { saved.draft.outcome_versions = null; },
    ({ saved }) => { saved.draft.outcome_versions = [{}]; },
    ({ saved }) => { delete saved.cited_metrics; },
    ({ saved }) => { saved.cited_metrics = [{}]; },
    ({ saved }) => { saved.draft.source_versions = [null]; },
    ({ saved }) => { saved.cited_sources = [null]; },
    ({ saved }) => { delete saved.cited_sources[0].period; },
    ({ saved, past }) => {
      saved.cited_sources[0].acquired_at = past.evidence[0].acquired_at = '2026-02-30T00:00:00Z';
    },
    ({ saved, past }) => {
      saved.cited_sources[0].period = past.evidence[0].period = {
        start_at: '2026-02-02T10:00:00Z', end_at: '2026-02-02T10:00:00Z', time_zone: '+00:00',
      };
    },
  ]) {
    const data = scenario();
    assert.ok(selectOffer(data.work, scope, version));
    change(data);
    assert.equal(selectOffer(data.work, scope, version), undefined);
  }
});

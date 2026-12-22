import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { candidateCsv } from '../src/candidate-csv.ts';

const fixture = new URL('../../crates/strait-contract/tests/fixtures/read_work.response.json', import.meta.url);
function readWorkFixture() {
  return JSON.parse(readFileSync(fixture, 'utf8')).result;
}

const header = '事業ID,目的,仕事ID,候補ID,会社名,地域,業種,確認日時,提案の根拠,未確認点,出典ID,出典版,所在,取得日時,公開日時,利用条件,開始日時（以上）,終了日時（未満）,UTCオフセット';
const unfiltered = { region: '', industry: '' };

test('出典ごとに全19列を出力し、空欄、日時、引用符と改行を保持する', () => {
  const work = readWorkFixture();
  const [blue, green] = work.candidates;
  const scope = '00000000-0000-4000-8000-000000000001,sales,00000000-0000-4000-8000-000000000003';
  Object.assign(blue, {
    region: null, industry: null, proposal_basis: '公開案内,「受付」\r\n"予約"',
    unverified: ['予約の有無', '受付の時間帯'],
  });
  blue.evidence.push({
    source: { source_id: '00000000-0000-4000-8000-000000000009', revision: 3 },
    locator: '架空資料, "12月版"', acquired_at: '2026-12-15T08:30:00-04:00',
    published_at: '2026-12-14T08:30:00-04:00', usage_terms: '社内比較のみ\n架空資料',
    period: { start_at: '2026-12-10T00:00:00-04:00', end_at: '2026-12-14T00:00:00-04:00', time_zone: '-04:00' },
  });
  green.unverified = [];
  const blueColumns = `${scope},00000000-0000-4000-8000-00000000000b,架空の青店,,,2026-12-15T10:30:00+09:00,"公開案内,「受付」\r\n""予約""","[""予約の有無"",""受付の時間帯""]"`;
  const blueRows = [
    `${blueColumns},00000000-0000-4000-8000-000000000005,1,https://blue.example.invalid/contact,2026-12-15T10:00:00+09:00,,架空資料の比較用,,,`,
    `${blueColumns},00000000-0000-4000-8000-000000000009,3,"架空資料, ""12月版""",2026-12-15T08:30:00-04:00,2026-12-14T08:30:00-04:00,"社内比較のみ\n架空資料",2026-12-10T00:00:00-04:00,2026-12-14T00:00:00-04:00,UTC-04:00`,
  ];
  const greenRow = `${scope},00000000-0000-4000-8000-00000000000c,架空の緑店,架空市,自転車修理,2026-12-16T10:30:00+09:00,公開案内に予約用フォームの記載がある。,[],00000000-0000-4000-8000-000000000007,2,https://green.example.invalid/contact,2026-12-16T10:00:00+09:00,,架空資料の比較用,,,`;

  const csv = candidateCsv(work, unfiltered);
  const expected = [header, ...blueRows, greenRow, ''].join('\r\n');
  assert.equal(csv, expected);
  assert.equal(candidateCsv(work, unfiltered, blue.candidate_id), [header, ...blueRows, ''].join('\r\n'));
  const bytes = new TextEncoder().encode(csv);
  assert.notDeepEqual([...bytes.subarray(0, 3)], [0xef, 0xbb, 0xbf]);
  assert.equal(new TextDecoder('utf-8', { fatal: true }).decode(bytes), expected);
});

test('絞り込み中の現行候補をIDで選び、同名の旧候補や下書きの引用を出さない', () => {
  const work = readWorkFixture();
  const [old, other] = work.candidates;
  old.in_comparison = false;
  const corrected = structuredClone(old);
  Object.assign(corrected, { candidate_id: '00000000-0000-4000-8000-00000000000d', in_comparison: true });
  corrected.evidence[0].source.revision = 2;
  corrected.evidence[0].locator = '訂正した予約案内';
  const namesake = { ...other, name: old.name, region: '別の架空市' };
  const otherIndustry = { ...other, candidate_id: '00000000-0000-4000-8000-00000000000e', industry: '別業種' };
  work.candidates = [old, namesake, otherIndustry, corrected];
  const filter = { region: ' 架空市 ', industry: ' 自転車修理 ' };

  const csv = candidateCsv(work, filter);
  assert.ok(csv);
  assert.equal(csv, candidateCsv(work, filter, corrected.candidate_id));
  assert.match(csv, new RegExp(`${corrected.candidate_id},架空の青店`));
  assert.match(csv, /,00000000-0000-4000-8000-000000000005,2,訂正した予約案内,/);
  assert.doesNotMatch(csv, /blue\.example\.invalid|予約案内ページの見直し|お話を伺えますか|別の架空市|別業種/);
  for (const candidateId of [old.candidate_id, namesake.candidate_id, otherIndustry.candidate_id, '']) {
    assert.equal(candidateCsv(work, filter, candidateId), undefined);
  }
  assert.equal(candidateCsv(work, { ...filter, region: '該当なし' }), undefined);
  const namesakes = candidateCsv(work, { region: '', industry: '自転車修理' });
  assert.ok(namesakes.includes(`${namesake.candidate_id},架空の青店,別の架空市`));
  assert.ok(namesakes.includes(`${corrected.candidate_id},架空の青店,架空市`));
});

test('選択内の候補ID重複や出典欠落を拒否し、別の正常な候補だけなら出力する', () => {
  const work = readWorkFixture();
  const [normal, suspect] = work.candidates;
  const normalCsv = candidateCsv(work, work.target, normal.candidate_id);
  assert.ok(normalCsv);

  const duplicate = { ...work, candidates: [...work.candidates, structuredClone(suspect)] };
  assert.equal(candidateCsv(duplicate, work.target), undefined);
  assert.equal(candidateCsv(duplicate, work.target, suspect.candidate_id), undefined);
  assert.equal(candidateCsv(duplicate, work.target, normal.candidate_id), normalCsv);

  suspect.evidence = [];
  assert.equal(candidateCsv(work, work.target), undefined);
  assert.equal(candidateCsv(work, work.target, suspect.candidate_id), undefined);
  assert.equal(candidateCsv(work, work.target, normal.candidate_id), normalCsv);
});

test('候補や根拠の型が崩れた場合はオブジェクトを出力しない', () => {
  for (const change of [
    item => { item.unverified = [{ internal: '社内用メモ' }]; },
    item => { item.evidence[0].source.revision = 0; },
    item => { item.evidence[0].acquired_at = '不明'; },
    item => { item.evidence[0].locator = null; },
  ]) {
    const work = readWorkFixture();
    change(work.candidates[1]);
    assert.equal(candidateCsv(work, work.target), undefined);
    assert.ok(candidateCsv(work, work.target, work.candidates[0].candidate_id));
  }
});

test('選択内の会社名や出典セルに式候補があればCSV全体を保留する', () => {
  for (const suspicious of ['=1', ' +1', '\u200b＝１', '\t控え', '−1', '＠表']) {
    const work = readWorkFixture();
    const [normal, suspect] = work.candidates;
    const normalCsv = candidateCsv(work, work.target, normal.candidate_id);
    assert.ok(normalCsv);
    for (const fields of [suspect, suspect.evidence[0]]) {
      const field = fields === suspect ? 'name' : 'usage_terms';
      const original = fields[field];
      fields[field] = suspicious;
      assert.equal(candidateCsv(work, work.target), undefined);
      assert.equal(candidateCsv(work, work.target, suspect.candidate_id), undefined);
      assert.equal(candidateCsv(work, work.target, normal.candidate_id), normalCsv);
      fields[field] = original;
    }
  }
});

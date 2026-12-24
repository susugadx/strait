import { useId, useLayoutEffect, useRef, useState } from 'react';
import { readWork } from './api.ts';
import type { Scope, Version } from './contract.ts';
import { isLatest, sameVersion } from './model.ts';
import { useReadFailure } from './read-access.ts';
import { comparisonRows, metricLabel, phaseLabel, type ReportRow } from './report-rows.ts';
import { assessments, changes, countLabel, fields, fieldText, type SheetPurpose, type SheetVersion } from './sheet.ts';
import './report-preview.css';

interface Props {
  token: string;
  scope: Scope<SheetPurpose>;
  saved: SheetVersion;
  latestReport?: SheetVersion;
  onCheck: () => void;
  onRevise: (version: Version) => void;
  onMismatch: () => Promise<void>;
}

const headings = { body: '報告文', uncertainties: '未確定事項', next_steps: '次の確認事項' };

// 画面の保存版と同じ内容が今回の読取で確認できたときだけ、その応答の値を使う。
function checkReport(expected: SheetVersion, drafts: SheetVersion[]) {
  const saved = drafts.find(item => sameVersion(item, expected));
  const rows = comparisonRows(saved?.references);
  const comparison = saved?.references.comparison;
  const original = expected.references.comparison;
  if (!saved || !rows || !comparison || !original
    || JSON.stringify(rows) !== JSON.stringify(comparisonRows(expected.references))
    || original.events !== comparison.events || original.receptions !== comparison.receptions
    || original.assessment !== comparison.assessment
    || fields.report.some(field => fieldText(field, saved.draft) !== fieldText(field, expected.draft))) return;
  return { saved, rows, comparison };
}

type CheckedReport = NonNullable<ReturnType<typeof checkReport>>;

function reportChanges(selected: CheckedReport, latest: CheckedReport) {
  const differences: { label: string; from: string; to: string }[] = [];
  function compare(label: string, from: string, to: string) {
    if (from !== to) differences.push({ label, from, to });
  }
  for (const field of fields.report) {
    compare(headings[field], fieldText(field, selected.saved.draft), fieldText(field, latest.saved.draft));
  }
  // comparisonRows は前期・後期それぞれイベント、実受付の順。期間共通の出典は一度だけ示す。
  selected.rows.forEach((row, index) => {
    const next = latest.rows[index];
    const phase = phaseLabel[row.phase];
    const metric = phase + ' · ' + metricLabel[row.metric];
    compare(metric + 'の定義', row.definition, next.definition);
    compare(metric + 'の件数', countLabel(row), countLabel(next));
    if (row.metric !== 'events') return;
    compare(phase + ' · 対象ID', row.subjectId, next.subjectId);
    compare(phase + ' · 開始日時（以上）', row.startAt, next.startAt);
    compare(phase + ' · 終了日時（未満）', row.endBefore, next.endBefore);
    compare(phase + ' · UTCオフセット', row.utcOffset, next.utcOffset);
    compare(phase + ' · 出典IDと版', sourceLabel(row), sourceLabel(next));
    compare(phase + ' · 出典の所在', row.locator, next.locator);
    compare(phase + ' · 取得日時', row.acquiredAt, next.acquiredAt);
    compare(phase + ' · 公開日時', row.publishedAt ?? '記載なし', next.publishedAt ?? '記載なし');
    compare(phase + ' · 利用条件', row.usageTerms, next.usageTerms);
  });
  for (const metric of ['events', 'receptions'] as const) {
    compare(metricLabel[metric] + 'の変化', changes[selected.comparison[metric]], changes[latest.comparison[metric]]);
  }
  compare('比較判定', assessments[selected.comparison.assessment], assessments[latest.comparison.assessment]);
  return differences;
}

function sourceLabel(row: ReportRow) {
  return `${row.sourceId} · 第 ${row.sourceRevision} 版`;
}

function ReportChanges({ selected, latest }: { selected: CheckedReport; latest: CheckedReport }) {
  const differences = reportChanges(selected, latest);
  return <details className="report-changes" data-testid="report-changes">
    <summary>第 {selected.saved.revision} 版と最新版（第 {latest.saved.revision} 版）の変更点</summary>
    {differences.length === 0 ? <p>報告の文章・4明細・判定に変更はありません。</p> : <>
      <p>保存した内容のうち、変更のある項目だけを表示しています。</p>
      {differences.map(({ label, from, to }) => <section key={label}>
        <h3>{label}</h3>
        <dl>
          <div><dt>選択版 · 第 {selected.saved.revision} 版</dt><dd>{from}</dd></div>
          <div><dt>最新版 · 第 {latest.saved.revision} 版</dt><dd>{to}</dd></div>
        </dl>
      </section>)}
    </>}
  </details>;
}

function ReportPeriod({ phase, rows }: { phase: ReportRow['phase']; rows: ReportRow[] }) {
  const metrics = rows.filter(row => row.phase === phase);
  const [source] = metrics;
  if (!source) return null;
  return <section className="report-body-period" data-testid="report-body-period" data-phase={phase}>
    <header>
      <h4>{phaseLabel[phase]}</h4>
      <p data-testid="report-body-range">
        {source.startAt} 以上 ～ {source.endBefore} 未満 · UTC{source.utcOffset}
      </p>
    </header>
    <dl className="report-body-metrics">
      {metrics.map(row => <div key={row.cell} data-testid="report-body-metric" data-cell={row.cell}>
        <dt>{metricLabel[row.metric]}</dt>
        <dd><strong>{countLabel(row)}</strong><p>{row.definition}</p></dd>
      </div>)}
    </dl>
    <dl className="report-body-source" data-testid="report-body-source">
      <div><dt>出典IDと版</dt><dd>{sourceLabel(source)}</dd></div>
      <div><dt>出典の所在</dt><dd>{source.locator}</dd></div>
      <div><dt>取得日時</dt><dd>{source.acquiredAt}</dd></div>
      <div><dt>対象ID</dt><dd>{source.subjectId}</dd></div>
    </dl>
  </section>;
}

export function ReportPreview({ token, scope, saved, latestReport, onCheck, onRevise, onMismatch }: Props) {
  const readFailed = useReadFailure();
  const headingId = useId();
  const previewId = useId();
  const comparisonId = useId();
  const [preview, setPreview] = useState<(CheckedReport & { checkedLatest?: CheckedReport })>();
  const [status, setStatus] = useState<'idle' | 'checking' | 'stopped'>('idle');
  const active = useRef<AbortController | null>(null);

  // 接続・仕事・選択版の変更や画面の再読込でこの欄を破棄する。
  useLayoutEffect(() => () => active.current?.abort(), []);

  async function check() {
    if (active.current || status === 'stopped') return;
    const request = new AbortController();
    active.current = request;
    onCheck();
    setStatus('checking');
    // readWork が仕事の一致と、保存版が引用する出典の対応を検証する。
    const latest = await readWork(token, scope, request.signal).catch(readFailed);
    if (request.signal.aborted) return;
    active.current = null;
    const checked = latest && checkReport(saved, latest.drafts);
    if (!latest || !checked) {
      setStatus('stopped');
      await onMismatch().catch(() => undefined);
      return;
    }
    const checkedLatest = latestReport && latestReport.artifact_id === saved.artifact_id && isLatest(latestReport, latest.drafts)
      ? checkReport(latestReport, latest.drafts) : undefined;
    setPreview({ ...checked, checkedLatest });
    setStatus('idle');
  }

  if (status === 'stopped') return null;
  const comparison = preview?.comparison;
  const checkedLatest = preview?.checkedLatest;
  const target = checkedLatest && latestReport && sameVersion(checkedLatest.saved, latestReport) ? checkedLatest : undefined;
  return <section className="panel report-body-preview" data-testid="report-body-preview" aria-labelledby={headingId}>
    <div className="panel-heading">
      <div>
        <h2 id={headingId}>報告文の社内プレビュー</h2>
        <p>保存済み · 第 {saved.revision} 版</p>
      </div>
      <button type="button" className="button secondary" data-testid="report-body-toggle"
        aria-controls={previewId} aria-expanded={!!preview} aria-disabled={status === 'checking'}
        onClick={() => {
          if (preview) setPreview(undefined);
          else void check();
        }}>
        {preview ? 'プレビューを閉じる' : 'プレビューを開く'}
      </button>
    </div>
    <p className="report-body-status" role="status">{status === 'checking' ? '閲覧許可と保存版を確認しています…' : ''}</p>
    <div id={previewId} hidden={!preview}>
      {preview && <div className="report-body-content" data-testid="report-body-content">
        <section className="report-body-lead">
          <h3>{headings.body}</h3>
          <p data-testid="report-body-body">{fieldText('body', preview.saved.draft)}</p>
        </section>
        <section aria-labelledby={comparisonId}>
          <h3 id={comparisonId}>保存時の前後の比較</h3>
          <div className="report-body-periods">
            {(['before', 'after'] as const).map(phase => <ReportPeriod key={phase} phase={phase} rows={preview.rows} />)}
          </div>
          {comparison && <div className="report-body-assessment" data-testid="report-body-assessment">
            <h4>保存時の比較判定</h4>
            <p>{assessments[comparison.assessment]}</p>
            <dl>
              {(['events', 'receptions'] as const).map(metric => <div key={metric}>
                <dt>{metricLabel[metric]}</dt><dd>{changes[comparison[metric]]}</dd>
              </div>)}
            </dl>
          </div>}
        </section>
        <div className="report-body-followup">
          {(['uncertainties', 'next_steps'] as const).map(field => <section key={field}>
            <h3>{headings[field]}</h3>
            <p data-testid={`report-body-${field}`}>{fieldText(field, preview.saved.draft)}</p>
          </section>)}
        </div>
        <dl className="report-body-identifiers" data-testid="report-body-identifiers">
          <div><dt>仕事ID</dt><dd>{scope.work_id}</dd></div>
          <div><dt>報告IDと版</dt><dd>{preview.saved.artifact_id} · 第 {preview.saved.revision} 版</dd></div>
        </dl>
      </div>}
      {preview && !target && <div className="reference-choice">
        <p>この報告の最新版を確認できませんでした。上部の「最新を読み込む」を押してください。</p>
      </div>}
      {preview && target && !sameVersion(saved, target.saved) && <div className="reference-choice">
        <p>確認時の最新版は第 {target.saved.revision} 版です。</p>
        <ReportChanges selected={preview} latest={target} />
        <button type="button" className="button secondary" onClick={() => onRevise(target.saved)}>
          最新版を開いて編集
        </button>
      </div>}
    </div>
  </section>;
}

import { EvidenceList } from './editor.tsx';
import { periodLabel } from './model.ts';
import { assessments, changes, countLabel, type References } from './sheet.ts';
import { UnitCostPanel } from './unit-cost-panel.tsx';

export function ReferenceDetails({ refs }: { refs: References }) {
  if (!refs.comparison) return <EvidenceList items={refs.evidence} notes={refs.content} />;
  const [before, after] = refs.content;
  const { comparison } = refs;
  return <>
    <table className="comparison-table" data-testid="comparison-table" aria-label="イベントと実受付の比較">
      <thead><tr><th scope="col">指標</th><th scope="col">前期</th><th scope="col">後期</th><th scope="col">変化</th></tr></thead>
      <tbody>
        {(['events', 'receptions'] as const).map(name =>
          <tr key={name}>
            <th scope="row">{name === 'events' ? 'イベント' : '実受付'}</th>
            <td>{countLabel(before[name])}</td>
            <td>{countLabel(after[name])}</td>
            <td><span className="pill">{changes[comparison[name]]}</span></td>
          </tr>)}
      </tbody>
    </table>
    <div className="basis-card" data-testid="assessment">
      <span className="field-caption">照合結果</span>
      <p>{assessments[comparison.assessment]}</p>
    </div>
    {refs.unit_cost && <UnitCostPanel unitCost={refs.unit_cost} />}
    <dl className="report-definitions">
      <dt>前期</dt><dd>{periodLabel(before.period)}</dd>
      <dt>後期</dt><dd>{periodLabel(after.period)}</dd>
      <dt>イベント</dt><dd>{before.event_definition}</dd>
      <dt>実受付</dt><dd>{before.reception_definition}</dd>
    </dl>
    <details className="report-sources">
      <summary>出典・取得日時・利用条件</summary>
      <p className="evidence-meta">対象 ID {before.subject_id}</p>
      <EvidenceList items={refs.evidence} periods={['前期 · ', '後期 · ']} />
    </details>
  </>;
}

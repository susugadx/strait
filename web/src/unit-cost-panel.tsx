import { EvidenceList } from './editor.tsx';
import type { Basis, UnitCost } from './unit-cost.ts';
import './unit-cost-panel.css';

const numberFormat = new Intl.NumberFormat('ja-JP');
const finality = { provisional: '暫定', final: '確定' };

function quantityLabel(value: string) {
  return numberFormat.format(BigInt(value));
}

function Measure({ label, basis }: { label: string; basis: Basis<'円' | '件'> }) {
  const { observation, unit } = basis.content;
  return <div>
    <dt>{label}</dt>
    <dd>{observation.state === 'measured' ? <>
      <strong>{quantityLabel(observation.value)} {unit}</strong>
      <span className="unit-cost-measure-status">{finality[observation.finality]}</span>
    </> : '未取得'}</dd>
  </div>;
}

export function UnitCostPanel({ unitCost }: { unitCost: UnitCost }) {
  const { cost, receptions, result } = unitCost;
  const calculated = result.state === 'calculated';
  const hasRemainder = calculated && result.remainder_yen !== '0';
  return <section className="unit-cost" data-testid="unit-cost" aria-labelledby="unit-cost-heading">
    <div className="unit-cost-body">
      <div className="unit-cost-heading">
        <h3 id="unit-cost-heading">後期の実受付1件あたりの費用</h3>
        {calculated && <span className="pill">{finality[result.finality]}</span>}
      </div>
      {calculated ? <>
        <p className="unit-cost-result">
          {hasRemainder && <span className="unit-cost-qualifier">整数商</span>}
          {quantityLabel(result.quotient_yen)} <span className="unit-cost-unit">円/件</span>
        </p>
        {hasRemainder && <p className="unit-cost-note">
          余り {quantityLabel(result.remainder_yen)} 円。1件あたりの費用は1円未満を切り捨てて表示しています。
        </p>}
      </> : <>
        <p className="unit-cost-result unit-cost-unavailable">算出不可</p>
        <p className="unit-cost-note">{result.state === 'zero_receptions'
          ? '実受付が 0 件のため、単価を算出できません。'
          : '費用または実受付件数が未取得です。'}</p>
      </>}
      <div className="unit-cost-breakdown">
        <p>計算式　費用 ÷ 実受付件数</p>
        <dl className="unit-cost-measures">
          <Measure label="費用" basis={cost} />
          <Measure label="実受付件数" basis={receptions} />
        </dl>
      </div>
    </div>
    <details className="unit-cost-sources">
      <summary>単価の出典・定義・利用条件</summary>
      <dl className="report-definitions">
        <dt>実受付の定義</dt><dd>{receptions.content.reception_definition}</dd>
      </dl>
      <EvidenceList items={[cost.evidence, receptions.evidence]} periods={['費用明細 · ', '実受付明細 · ']} />
    </details>
  </section>;
}

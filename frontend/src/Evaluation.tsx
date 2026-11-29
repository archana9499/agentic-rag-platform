import { useState } from 'react'
import { measures, runs } from './evaluationData'
import { Icon, number } from './ui'

function MetricChart({ title, unit, points, format }: {
  title: string; unit: string; points: readonly number[]; format: (value: number) => string
}) {
  const maximum = Math.max(...points)
  return <section className="card chart" aria-label={title}><div className="panel-head"><h2>{title}</h2><span className="pill">{unit}</span></div>
    {runs.map((run, index) => <div className="series" key={run.name}>
      <div><strong>{run.name}</strong><span>{format(points[index])}</span></div>
      <div className="bar-track" aria-hidden="true"><div className={run.accent} style={{ width: (maximum ? points[index] / maximum * 100 : 0) + '%' }} /></div>
    </div>)}
  </section>
}

export default function Evaluation() {
  const [scope, setScope] = useState<'matched' | 'applicable'>('matched')
  const sections = ['answered', 'abstained', 'failed'] as const
  return <>
    <div className="page-head"><div className="title-row"><h1>Evaluation</h1><span className="pill historical">Historical development results</span></div><p>Recorded experimental results, separate from current workspace activity.</p></div>
    <section className="card methodology"><h2>Evaluation Scope &amp; Methodology</h2>
      <p>This development study compares Standard RAG and two Agentic RAG configurations across 16 benchmark questions, focusing on retrieval effectiveness, execution reliability, latency and computational cost.</p>
      <ul><li><strong>Standard RAG:</strong> one retrieval followed by one generation call.</li>
        <li><strong>Original Agentic:</strong> a bounded agent with access to scoped document tools.</li>
        <li><strong>Amended Agentic:</strong> clarified tool use and reserved the final turn for answer generation.</li></ul>
      <p>The development split contains seven PDFs. A further 13 PDFs and 34 questions remain held out. Human answer-quality scoring is incomplete. Gold-evidence overlap does not establish correctness or citation faithfulness, and these results do not establish generalisation.</p>
      <a className="button small" href="#evaluation/report">Read the technical report <Icon name="arrow" size={15} /></a>
    </section>
    <div className="metrics">{([
      ['Development questions', '16', 'documents'],
      ['Recorded evaluations', '48', 'evaluation'],
      ['Reconciled development cost', '$0.165872', 'layers'],
    ] as const).map(([label, value, icon]) => <div className="card metric" key={label}><span className="icon-tile"><Icon name={icon} /></span><div><span>{label}</span><strong>{value}</strong></div></div>)}</div>
    <div className="evaluation-grid">
      <section className="card chart"><div className="panel-head"><h2>Execution outcomes</h2><span className="pill">16 per configuration</span></div>
        <div className="legend">{sections.map((section) => <span key={section}><i className={section} />{section}</span>)}</div>
        {runs.map((run) => <div className="series" key={run.name}>
          <div><strong>{run.name}</strong><span>{run.answered + run.abstained}/16 completed</span></div>
          <div className="stack-bar" role="img" aria-label={run.name + ': ' + run.answered + ' answered, ' + run.abstained + ' abstained, ' + run.failed + ' failed'}>{sections.map((section) => run[section] > 0 && <span key={section} className={section} style={{ flex: run[section] }}>{run[section]}</span>)}</div>
        </div>)}
      </section>
      <section className="card chart"><div className="panel-head"><h2>Median latency</h2><span className="pill">Seconds</span></div>
        {runs.map((run) => <div className="series" key={run.name}>
          <div><strong>{run.name}</strong><span>{run.latency[1].toFixed(3)} s</span></div>
          <div className="bar-track" aria-hidden="true"><div className={run.accent} style={{ width: (run.latency[1] / 6 * 100) + '%' }} /></div>
        </div>)}
        <p className="muted chart-note">Includes all scheduled evaluations, including failures.</p>
      </section>
    </div>
    <section className="card evaluation-table">
      <div className="panel-head"><h2>Retrieval and citation coverage</h2><div className="segmented" role="group" aria-label="Question subset"><button aria-pressed={scope === 'matched'} onClick={() => setScope('matched')}>Matched questions</button><button aria-pressed={scope === 'applicable'} onClick={() => setScope('applicable')}>All applicable</button></div></div>
      <p className="inset muted">{scope === 'matched' ? 'Same five applicable questions across all configurations. This small subset reflects cases with available evidence metrics.' : 'Different applicable question subsets (14, 5 and 9). Compare these means descriptively.'}</p>
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Coverage metrics"><table>
        <thead><tr><th scope="col">Metric</th>{runs.map((run, i) => <th scope="col" key={run.name}>{run.name} (n={scope === 'matched' ? 5 : [14, 5, 9][i]})</th>)}</tr></thead>
        <tbody>{measures.map((measure) => <tr key={measure.label}><th scope="row">{measure.label}</th>{measure[scope].map((value, i) => <td key={i}>{value}</td>)}</tr>)}</tbody>
      </table></div>
    </section>
    <details className="card methodology"><summary>Metric definitions</summary><dl className="metric-definitions">
      <dt>Hit@5</dt><dd>Share of applicable questions with a gold-evidence hit in the first five returned passages.</dd>
      <dt>MRR</dt><dd>Mean reciprocal rank of the first gold-evidence hit. An absent hit contributes zero.</dd>
      <dt>Full-span coverage</dt><dd>Share of annotated evidence ranges fully covered by returned or cited passages.</dd>
      <dt>Overlap fraction</dt><dd>Partial character overlap with annotated evidence ranges.</dd>
      <dt>Citation document and page coverage</dt><dd>Coverage measured by citation source coordinates.</dd>
    </dl></details>
    <div className="evaluation-grid">
      <MetricChart title="Final citation full-span coverage" unit={scope === 'matched' ? 'Matched' : 'All applicable'} points={measures[6][scope].map(parseFloat)} format={(value) => value + '%'} />
      <MetricChart title="Total tokens" unit="Input + output" points={runs.map((run) => run.input + run.output)} format={(value) => number.format(value)} />
      <MetricChart title="Reconciled cost" unit="USD" points={runs.map((run) => run.cost)} format={(value) => '$' + value.toFixed(7)} />
      <MetricChart title="Invalid-citation failures" unit="Cases" points={runs.map((run) => run.citation)} format={String} />
    </div>
    <section className="card evaluation-table">
      <div className="panel-head"><h2>Usage and failures</h2></div>
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Usage and failures table"><table>
        <thead><tr><th scope="col">Metric</th>{runs.map((run) => <th scope="col" key={run.name}>{run.name}</th>)}</tr></thead>
        <tbody>{([
          ['Provider attempts', runs.map((r) => r.sends)],
          ['Input tokens', runs.map((r) => number.format(r.input))],
          ['Output tokens', runs.map((r) => number.format(r.output))],
          ['Reconciled cost (USD)', runs.map((r) => '$' + r.cost.toFixed(7))],
          ['Mean / max latency (s)', runs.map((r) => r.latency[0].toFixed(3) + ' / ' + r.latency[2].toFixed(3))],
          ['Tool calls / succeeded', runs.map((r) => r.tools + ' / ' + r.successfulTools)],
          ['Search / page / chunk calls', runs.map((r) => r.search + ' / ' + r.pages + ' / ' + r.chunks)],
          ['Turn-limit failures', runs.map((r) => r.turn)],
          ['Invalid-citation failures', runs.map((r) => r.citation)],
        ] as const).map(([label, values]) => <tr key={label}><th scope="row">{label}</th>{values.map((value, i) => <td key={i}>{value}</td>)}</tr>)}</tbody>
      </table></div>
    </section>
    <aside className="card methodology"><h2>Engineering trade-offs</h2><p>The amended agent eliminated six turn-limit failures and used 11 fewer provider attempts and 17 fewer tools than the original agent. Six citation failures remained. Standard completed all 16 runs with the lowest median latency and recorded cost in this development study.</p></aside>
  </>
}


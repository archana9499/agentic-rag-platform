import type { DocumentSummary } from './api/documents'
import { pageLabel } from './navigation'
import { Icon, number } from './ui'
import type { IconName } from './ui'

const features = [
  ['documents', 'Upload, index and manage your source PDFs.'],
  ['search', 'Find relevant passages by meaning, with page-level provenance.'],
  ['assistant', 'Ask follow-up questions and inspect the cited evidence.'],
  ['comparison', 'Compare Standard and Agentic RAG on the same question.'],
  ['evaluation', 'Explore measured outcomes from the development benchmark.'],
] as const

export default function Overview({ documents, available, onDetail }: {
  documents: DocumentSummary[]; available: boolean; onDetail: (id: string) => void
}) {
  const indexed = documents.filter((document) => document.indexing_status === 'indexed')
  const metrics: [string, number, IconName, string][] = [
    ['Total documents', documents.length, 'documents', 'documents'],
    ['Indexed documents', indexed.length, 'check', 'search'],
    ['Indexed chunks', indexed.reduce((sum, document) => sum + document.indexed_chunk_count, 0), 'layers', 'comparison'],
  ]
  return <>
    <section className="hero" aria-labelledby="hero-title">
      <div className="hero-copy"><h1 id="hero-title">Knowledge, unlocked.</h1><p>Discover, connect and reason across your documents.</p>
        <div className="actions"><a className="button primary" href="#documents"><Icon name="upload" size={17} /> Upload documents</a><a className="button hero-secondary" href="#assistant">Open AI assistant <Icon name="arrow" size={17} /></a></div>
      </div>
      <div className="hero-art" aria-hidden="true"><i /><i /><i /><span className="orbit-point one" /><span className="orbit-point two" /><span className="orbit-point three" /><span className="hero-symbol"><Icon name="logo" size={64} /></span></div>
    </section>
    <section className="metrics" aria-label="Document statistics">{metrics.map(([label, value, icon, accent]) =>
      <div className={'card metric accent-' + accent} key={label}><span className="icon-tile"><Icon name={icon} /></span><div><span>{label}</span><strong>{available ? number.format(value) : '—'}</strong></div></div>)}</section>
    <section className="overview-features"><div className="section-title"><h2>Explore your workspace</h2></div>
      <div className="feature-grid">{features.map(([item, description]) => <a className={'card feature accent-' + item} href={'#' + item} key={item}>
        <span className="icon-tile"><Icon name={item} /></span><Icon name="arrow" size={17} /><h3>{pageLabel[item]}</h3><p>{description}</p>
      </a>)}</div>
    </section>
    {documents.length > 0 && <section className="card recent"><div className="panel-head"><h2>Recent documents</h2><a href="#documents">View library <Icon name="arrow" size={15} /></a></div>
      {documents.slice(0, 3).map((document) => <button key={document.id} className="recent-file" onClick={() => onDetail(document.id)}><Icon name="documents" size={17} />{document.filename}<span>{document.page_count} pages</span></button>)}
    </section>}
  </>
}


import { useState } from 'react'
import type { FormEvent } from 'react'
import type { DocumentSummary, SourceLocation } from './api/documents'
import { Passage, readablePassage } from './Passage'
import { searchDocuments } from './api/search'
import type { SearchHit } from './api/search'
import { Empty, Icon, Loading, message, Notice } from './ui'

export default function SearchPanel({ documents, onDetail }: { documents: DocumentSummary[]; onDetail: (id: string, source: SourceLocation) => void }) {
  const [query, setQuery] = useState('')
  const [documentId, setDocumentId] = useState('')
  const [loading, setLoading] = useState(false)
  const [result, setResult] = useState<{ query: string; hits: SearchHit[] }>()
  const [error, setError] = useState('')
  const indexed = documents.filter((document) => document.indexing_status === 'indexed')
  const selected = indexed.some((document) => document.id === documentId) ? documentId : ''
  const hits = result?.hits.filter((hit) => indexed.some((document) => document.id === hit.document_id))

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const term = query.trim()
    if (!term || loading || !indexed.length) return
    setLoading(true)
    setError('')
    setResult(undefined)
    try { setResult({ query: term, hits: await searchDocuments(term, selected) }) }
    catch (error) { setError(message(error, 'Could not search. Check the API connection.')) }
    finally { setLoading(false) }
  }

  return <>
    <div className="page-head"><h1>Semantic Search</h1><p>Find passages by meaning across indexed PDFs.</p></div>
    <form className="card search-bar" onSubmit={submit}>
      <label className="field search-field"><span>Search query</span><span className="input-icon"><Icon name="search" size={19} /><input type="search" value={query} maxLength={2000} required disabled={loading} placeholder="Search your documents…" onChange={(event) => setQuery(event.target.value)} /></span></label>
      <label className="field"><span>Document scope</span><select value={selected} disabled={loading} onChange={(event) => { setDocumentId(event.target.value); setResult(undefined) }}><option value="">All indexed documents</option>{indexed.map((document) => <option key={document.id} value={document.id}>{document.filename}</option>)}</select></label>
      <button className="button primary" type="submit" disabled={loading || !query.trim() || !indexed.length}>Search</button>
    </form>
    {loading && <div className="card"><Loading label="Finding relevant passages…" /></div>}
    {error && <Notice error>{error}</Notice>}
    {!result && !loading && !error && <section className="card"><Empty icon="search" title={indexed.length ? 'Find a passage' : 'No indexed documents'}>
      <p>{indexed.length ? 'Search results are extracted source text, separate from generated answers.' : 'Upload and index a PDF to start searching.'}</p>
      {!indexed.length && <a className="button" href="#documents">Open documents <Icon name="arrow" size={16} /></a>}
    </Empty></section>}
    {hits?.length === 0 && <div className="card"><Empty icon="search" title="No relevant passages"><p>No passages met the configured similarity threshold. Try a different query or document scope.</p></Empty></div>}
    {!!hits?.length && <section aria-label="Search results"><div className="section-title"><h2>{hits.length} {hits.length === 1 ? 'passage' : 'passages'}</h2><p>Query: {result?.query}</p></div>
      <ol className="results">{hits.map((hit) => <li className="card result-card" key={hit.document_id + ':' + hit.page_number + ':' + hit.chunk_index}>
        <div className="result-head"><span className="icon-tile"><Icon name="documents" size={18} /></span><div><h3>{hit.filename}</h3><p className="muted">Page {hit.page_number} · Chunk {hit.chunk_index}</p></div><span className="pill score" title="Cosine similarity">{hit.score.toFixed(3)} similarity</span></div>
        {hit.text.length > 380 ? <><p className="excerpt">{readablePassage(hit.text).slice(0, 380)}…</p>
          <details><summary>Read full excerpt</summary><Passage text={hit.text} /></details></> : <Passage text={hit.text} />}
        <div className="result-foot"><span>Characters {hit.char_start}–{hit.char_end}</span><button className="text-button" onClick={() => onDetail(hit.document_id, { ...hit, expected_text: hit.text })}>View source <Icon name="arrow" size={15} /></button></div>
      </li>)}</ol>
    </section>}
  </>
}


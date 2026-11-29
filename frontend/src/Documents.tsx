import { useEffect, useRef, useState } from 'react'
import type { Dispatch, SetStateAction } from 'react'
import { deleteDocument, getDocument, getSourcePage, indexDocument, uploadDocument, verifyIndex } from './api/documents'
import type { DocumentDetail, DocumentSummary, SourceLocation } from './api/documents'
import { Passage, sliceCharacters } from './Passage'
import { Dialog, Empty, formatBytes, Icon, Loading, message, Notice, number } from './ui'

const statusLabel = { pending: 'Not indexed', indexing: 'Indexing', indexed: 'Indexed', failed: 'Indexing failed' }
const indexLabel = { pending: 'Index PDF', indexing: 'Indexing…', indexed: 'Reindex', failed: 'Retry index' }
const date = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' })

export function Documents({ documents, setDocuments, loading, loadError, reload, onDetail }: {
  documents: DocumentSummary[]
  setDocuments: Dispatch<SetStateAction<DocumentSummary[]>>
  loading: boolean; loadError: string; reload: () => void; onDetail: (id: string) => void
}) {
  const input = useRef<HTMLInputElement>(null)
  const [drag, setDrag] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [working, setWorking] = useState('')
  const [checking, setChecking] = useState('')
  const [confirm, setConfirm] = useState<DocumentSummary>()
  const [feedback, setFeedback] = useState<{ text: string; error?: boolean }>()
  const busy = loading || uploading || !!working || !!checking

  async function check(document: DocumentSummary) {
    setChecking(document.id)
    setFeedback(undefined)
    try {
      const result = await verifyIndex(document.id)
      const prefix = result.verified ? 'Index verified · ' + result.point_count + ' vectors. ' : 'Index needs attention. '
      setFeedback({ text: prefix + result.detail, error: !result.verified })
    } catch (error) {
      setFeedback({ text: message(error, 'Could not verify the index.'), error: true })
    } finally { setChecking('') }
  }

  async function upload(file: File) {
    if (busy || loadError) return
    if (!file.name.toLowerCase().endsWith('.pdf')) {
      setFeedback({ text: 'Select a PDF file.', error: true })
      return
    }
    setFeedback(undefined)
    setUploading(true)
    try {
      const document = await uploadDocument(file)
      setDocuments((items) => [document, ...items])
      setFeedback({ text: 'Uploaded ' + document.filename + '.' })
    } catch (error) {
      setFeedback({ text: message(error, 'Could not upload the PDF. Check the API connection.'), error: true })
    } finally { setUploading(false) }
  }

  async function update(document: DocumentSummary, remove = false) {
    setWorking(document.id)
    setConfirm(undefined)
    setFeedback(undefined)
    try {
      if (remove) {
        await deleteDocument(document.id)
        setDocuments((items) => items.filter((item) => item.id !== document.id))
      } else {
        const updated = await indexDocument(document.id, document.indexing_status === 'indexed')
        setDocuments((items) => items.map((item) => item.id === updated.id ? updated : item))
      }
      setFeedback({ text: (remove ? 'Deleted ' : 'Index ready for ') + document.filename + '.' })
    } catch (error) {
      setFeedback({ text: message(error, remove ? 'Could not delete the PDF.' : 'Could not index the PDF.'), error: true })
      reload()
    } finally { setWorking('') }
  }

  return <>
    <div className="page-head"><h1>Documents</h1><p>Manage the PDFs that power search and cited answers.</p></div>
    <section className={'drop-zone' + (drag ? ' dragging' : '')} aria-label="PDF upload"
      onDragOver={(event) => { event.preventDefault(); if (!busy && !loadError) setDrag(true) }}
      onDragLeave={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDrag(false) }}
      onDrop={(event) => {
        event.preventDefault()
        setDrag(false)
        if (busy || loadError) return
        const files = event.dataTransfer.files
        if (files.length > 1) setFeedback({ text: 'Upload one PDF at a time.', error: true })
        else if (files[0]) void upload(files[0])
      }}>
      <span className="icon-tile"><Icon name="upload" size={25} /></span>
      <div><h2>Drop a PDF here</h2><p>One PDF at a time. Text extraction starts after upload.</p></div>
      <input ref={input} type="file" accept=".pdf,application/pdf" hidden onChange={(event) => {
        const file = event.currentTarget.files?.[0]
        event.currentTarget.value = ''
        if (file) void upload(file)
      }} />
      <button className="button primary" type="button" disabled={busy || !!loadError} onClick={() => input.current?.click()}><Icon name="upload" size={16} /> Browse files</button>
    </section>
    {uploading && <Loading label="Uploading and extracting PDF text…" />}
    {checking && <Loading label="Checking the stored vectors and source provenance…" />}
    {feedback && <Notice error={feedback.error}>{feedback.text}</Notice>}
    <section className="card library" aria-busy={loading} aria-labelledby="library-heading">
      <div className="panel-head"><h2 id="library-heading">Document library</h2>{!loading && !loadError && <span className="pill">{documents.length} {documents.length === 1 ? 'document' : 'documents'}</span>}</div>
      {loading ? <Loading label="Loading document library…" /> : loadError ? <div className="inset"><Notice error>{loadError}</Notice><button className="button" onClick={reload}>Retry</button></div> :
        documents.length === 0 ? <Empty icon="documents" title="Your library is empty"><p>Upload a PDF to get started, then index it for semantic search.</p></Empty> :
        <div className="table-scroll" tabIndex={0} role="region" aria-label="Document library table"><table>
          <thead><tr><th scope="col">Document</th><th scope="col">Uploaded</th><th scope="col">Pages</th><th scope="col">Chunks</th><th scope="col">Index status</th><th scope="col">Actions</th></tr></thead>
          <tbody>{documents.map((document) => <tr key={document.id}>
            <td><button className="file-link" onClick={() => onDetail(document.id)}><span className="icon-tile"><Icon name="documents" size={17} /></span><span><strong>{document.filename}</strong><small>{formatBytes(document.size_bytes)}{document.read_only ? ' · Read-only sample' : ''}</small></span></button></td>
            <td>{date.format(new Date(document.created_at))}</td><td>{number.format(document.page_count)}</td><td>{number.format(document.chunk_count)}</td>
            <td><span className="pill" data-status={working === document.id ? 'indexing' : document.indexing_status}>{working === document.id ? 'Processing' : document.chunk_count === 0 ? 'No extractable text' : statusLabel[document.indexing_status]}</span></td>
            <td><div className="row-actions">{document.indexing_status === 'indexed' && <button className="button small" disabled={busy} onClick={() => void check(document)}>{checking === document.id ? 'Checking…' : 'Check index'}</button>}{!document.read_only && <><button className="button small" disabled={busy || document.indexing_status === 'indexing' || document.chunk_count === 0} onClick={() => void update(document)}>{indexLabel[document.indexing_status]}</button><button className="icon-button danger" disabled={busy} aria-label={'Delete ' + document.filename} title="Delete PDF" onClick={() => setConfirm(document)}><Icon name="trash" size={17} /></button></>}</div></td>
          </tr>)}</tbody>
        </table></div>}
    </section>
    {confirm && <Dialog title="Delete document?" onClose={() => setConfirm(undefined)}><p><strong>{confirm.filename}</strong> and its extracted text and index will be deleted.</p>
      <div className="actions dialog-actions"><button className="button" onClick={() => setConfirm(undefined)}>Cancel</button><button className="button destructive" onClick={() => void update(confirm, true)}>Delete document</button></div></Dialog>}
  </>
}

export function DocumentDetails({ id, source, onClose }: { id: string; source?: SourceLocation; onClose: () => void }) {
  const [offset, setOffset] = useState(0)
  const [target, setTarget] = useState(source)
  const [pageText, setPageText] = useState<string>()
  const [attempt, setAttempt] = useState(0)
  const [data, setData] = useState<DocumentDetail>()
  const [error, setError] = useState('')
  const selectedElement = useRef<HTMLElement>(null)
  const limit = 10
  useEffect(() => {
    const controller = new AbortController()
    Promise.all([
      getDocument(id, offset, limit, controller.signal, target),
      target?.chunk_index === null ? getSourcePage(id, target.page_number, controller.signal) : undefined,
    ]).then(([result, page]) => {
      if (!controller.signal.aborted) {
        setData(result)
        setPageText(page?.text)
      }
    }).catch((error) => {
      if (!controller.signal.aborted) setError(message(error, 'Could not load the document.'))
    })
    return () => controller.abort()
  }, [id, offset, attempt, target])
  useEffect(() => {
    if (data && target) selectedElement.current?.scrollIntoView({ block: 'nearest' })
  }, [data, target])
  const move = (next: number) => { setData(undefined); setError(''); setTarget(undefined); setOffset(next) }
  const pageExcerpt = target?.chunk_index === null && pageText !== undefined
    ? sliceCharacters(pageText, target.char_start, target.char_end) : undefined
  return <Dialog title={data?.filename ?? 'Document details'} onClose={onClose}>
    {error ? <><Notice error>{error}</Notice><button className="button" onClick={() => { setError(''); setAttempt(attempt + 1) }}>Retry</button></> :
      !data ? <Loading label="Loading source document…" /> : <>
        <div className="metadata"><span>{formatBytes(data.size_bytes)}</span><span>{data.page_count} pages</span><span>{data.indexed_chunk_count} indexed chunks</span><span>{statusLabel[data.indexing_status]}</span></div>
        {data.indexing_error && <Notice error>{data.indexing_error}</Notice>}
        {data.pages_without_text.length > 0 && <Notice>No extractable text on page(s) {data.pages_without_text.join(', ')}. OCR is unavailable.</Notice>}
        <h3>Extracted text</h3>
        {target && pageExcerpt !== undefined && <div ref={(element) => { selectedElement.current = element }} className="source-card selected-source"><h4>Page {target.page_number} · Characters {target.char_start}–{target.char_end}</h4>
          {target.expected_text !== undefined && target.expected_text !== pageExcerpt ? <Notice error>The stored page no longer matches the original citation.</Notice> : <Passage text={pageExcerpt} />}
        </div>}
        {!data.chunks.length && <p className="muted">No extracted chunks.</p>}
        {data.chunks.map((chunk) => {
          const selected = target?.page_number === chunk.page_number && target.chunk_index === chunk.chunk_index
          const excerpt = selected ? sliceCharacters(chunk.text, target.char_start - chunk.char_start, target.char_end - chunk.char_start) : chunk.text
          const stale = selected && (target.char_start < chunk.char_start || target.char_end > chunk.char_end
            || (target.expected_text !== undefined && target.expected_text !== excerpt))
          return <details ref={selected ? (element) => { selectedElement.current = element } : undefined} className={'source-card' + (selected ? ' selected-source' : '')} open={selected || undefined} key={chunk.page_number + ':' + chunk.chunk_index}><summary>Page {chunk.page_number} · Chunk {chunk.chunk_index} · Characters {chunk.char_start}–{chunk.char_end}</summary>
            {stale
              ? <Notice error>The stored chunk no longer matches the original citation range.</Notice>
              : <Passage text={excerpt} />}
          </details>
        })}
        {data.chunk_count > limit && <div className="actions dialog-actions"><button className="button" disabled={data.chunk_offset === 0} onClick={() => move(Math.max(0, data.chunk_offset - limit))}>Previous</button><span>{data.chunk_offset + 1}–{data.chunk_offset + data.chunks.length} of {data.chunk_count}</span><button className="button" disabled={data.chunk_offset + limit >= data.chunk_count} onClick={() => move(data.chunk_offset + limit)}>Next</button></div>}
      </>}
  </Dialog>
}


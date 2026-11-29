import { useEffect, useRef, useState } from 'react'
import HealthStatus from './HealthStatus'
import SearchPanel from './SearchPanel'
import ChatPanel from './ChatPanel'
import { Documents, DocumentDetails } from './Documents'
import Evaluation from './Evaluation'
import Overview from './Overview'
import TechnicalReport from './TechnicalReport'
import { apiBaseUrl } from './api/base'
import { listDocuments } from './api/documents'
import type { DocumentSummary, SourceLocation } from './api/documents'
import { pageFromHash, pageLabel, pages } from './navigation'
import { Icon } from './ui'

export default function App() {
  const [page, setPage] = useState(() => pageFromHash(location.hash))
  const [dark, setDark] = useState(() => localStorage.getItem('aurora-theme') === 'dark')
  const [collapsed, setCollapsed] = useState(false)
  const [menu, setMenu] = useState(false)
  const [documents, setDocuments] = useState<DocumentSummary[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [detail, setDetail] = useState<{ id: string; source?: SourceLocation }>()
  const [demo, setDemo] = useState({ enabled: false, live_ai: false })
  const openDetail = (id: string, source?: SourceLocation) => setDetail({ id, source })
  const main = useRef<HTMLElement>(null)

  useEffect(() => {
    const controller = new AbortController()
    fetch(apiBaseUrl + '/demo-policy', { signal: controller.signal })
      .then((response) => response.ok && response.json()).then((policy) => { if (policy) setDemo(policy) })
      .catch(() => undefined)
    return () => controller.abort()
  }, [])

  useEffect(() => {
    const navigate = () => {
      setPage(pageFromHash(location.hash))
      setMenu(false)
      window.scrollTo(0, 0)
      main.current?.focus()
    }
    window.addEventListener('hashchange', navigate)
    return () => window.removeEventListener('hashchange', navigate)
  }, [])

  useEffect(() => {
    document.documentElement.dataset.theme = dark ? 'dark' : 'light'
    localStorage.setItem('aurora-theme', dark ? 'dark' : 'light')
  }, [dark])
  useEffect(() => { document.title = pageLabel[page] + ' · AI Knowledge Intelligence Platform' }, [page])

  useEffect(() => {
    const controller = new AbortController()
    listDocuments(controller.signal).then(setDocuments).catch(() => {
      if (!controller.signal.aborted) setError('Could not load the document library.')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [attempt])
  const refresh = () => { setError(''); setLoading(true); setAttempt((value) => value + 1) }

  return <div className={'workspace ' + (collapsed ? 'compact' : '')}>
    <button className="skip" onClick={() => main.current?.focus()}>Skip to workspace</button>
    {menu && <button className="scrim" aria-label="Close navigation" onClick={() => setMenu(false)} />}
    <aside id="workspace-navigation" className={'sidebar ' + (menu ? 'open' : '')} aria-label="Workspace sidebar">
      <a href="#overview" className="brand" onClick={() => setMenu(false)}>
        <span className="brand-mark"><Icon name="logo" size={23} /></span>
        <span className="brand-copy"><strong>AI Knowledge</strong><span>Intelligence Platform</span></span>
      </a>
      <nav aria-label="Workspace">{pages.map((item) =>
        <a key={item} href={'#' + item} className={'nav-item accent-' + item} title={pageLabel[item]} aria-label={pageLabel[item]}
          onClick={() => setMenu(false)} aria-current={page === item || page === 'report' && item === 'evaluation' ? 'page' : undefined}>
          <Icon name={item} size={18} /><span>{pageLabel[item]}</span>
        </a>)}</nav>
      <button className="collapse-button nav-item" type="button" onClick={() => setCollapsed(!collapsed)} aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'} title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}>
        <Icon name="collapse" size={18} /><span>Collapse sidebar</span>
      </button>
    </aside>
    <div className="workspace-body">
      <header className="topbar">
        <div className="topbar-context"><button className="icon-button mobile-menu" aria-label="Toggle navigation" aria-expanded={menu} aria-controls="workspace-navigation" onClick={() => setMenu(!menu)}><Icon name="menu" /></button><span>Workspace</span><span className="separator">/</span><strong>{pageLabel[page]}</strong></div>
        <div className="topbar-actions"><HealthStatus /><button className="icon-button theme-button" aria-label={dark ? 'Switch to light theme' : 'Switch to dark theme'} title={dark ? 'Light theme' : 'Dark theme'} onClick={() => setDark(!dark)}><Icon name={dark ? 'sun' : 'moon'} size={18} /></button></div>
      </header>
      <main tabIndex={-1} ref={main} className={'main accent-' + page}>
        {page === 'overview' && <Overview documents={documents} available={!loading && !error} onDetail={openDetail} />}
        {demo.enabled && page !== 'report' && <p className="notice">Public demo. Uploads are temporary. Please avoid confidential, sensitive or personal material. AI requests may send relevant excerpts and conversation context to OpenAI.</p>}
        {page === 'documents' && <Documents documents={documents} setDocuments={setDocuments} loading={loading} loadError={error} reload={refresh} onDetail={openDetail} />}
        <div hidden={page !== 'search'}><SearchPanel documents={documents} onDetail={openDetail} /></div>
        <div hidden={page !== 'assistant'}><ChatPanel demo={demo.enabled} aiPaused={demo.enabled && !demo.live_ai} documents={documents} onDetail={openDetail} /></div>
        <div hidden={page !== 'comparison'}><ChatPanel compare demo={demo.enabled} aiPaused={demo.enabled && !demo.live_ai} documents={documents} onDetail={openDetail} /></div>
        {page === 'evaluation' && <Evaluation />}
        {page === 'report' && <TechnicalReport />}
      </main>
    </div>
    {detail && <DocumentDetails key={detail.id + ':' + detail.source?.page_number + ':' + detail.source?.chunk_index} id={detail.id} source={detail.source} onClose={() => setDetail(undefined)} />}
  </div>
}


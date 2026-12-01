import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { askQuestion, chatModeLabel, compareDemo } from './api/chat'
import type { ChatAnswer, ChatMode, ConversationContext } from './api/chat'
import type { DocumentSummary, SourceLocation } from './api/documents'
import { Dialog, Empty, Icon, Loading, message, Notice, number } from './ui'
import { replaceMode } from './turnResponses'
import { MarkdownAnswer, Passage } from './Passage'

interface ResponseState {
  pending?: boolean
  answer?: ChatAnswer
  error?: string
}
interface Turn {
  id: number
  question: string
  documentId: string
  documentName: string
  modes: ChatMode[]
  context?: ConversationContext
  responses: Partial<Record<ChatMode, ResponseState>>
}
const both: ChatMode[] = ['standard', 'agent']
const latency = (ms: number) => (ms / 1000).toFixed(2) + ' s'
const measured = (value: number | undefined) => value == null ? 'Unavailable' : number.format(value)
const cost = (value: number | null | undefined) => value == null ? 'Unavailable' : '$' + value.toFixed(8)
type OpenSource = (id: string, source: SourceLocation) => void

function ComparisonMetrics({ responses }: { responses: Turn['responses'] }) {
  const answers = both.map((mode) => responses[mode]?.answer)
  const sum = (answer?: ChatAnswer) => {
    const usage = answer?.token_usage
    return usage?.input_tokens != null && usage.output_tokens != null ? usage.input_tokens + usage.output_tokens : undefined
  }
  const metrics = [
    { label: 'Total latency', value: (a?: ChatAnswer) => a?.total_ms ?? a?.response_ms, format: latency, chart: true },
    { label: 'Retrieval', value: (a?: ChatAnswer) => a?.retrieval_ms, format: latency },
    { label: 'Generation', value: (a?: ChatAnswer) => a?.generation_ms, format: latency },
    { label: 'Input tokens', value: (a?: ChatAnswer) => a?.token_usage?.input_tokens, format: measured },
    { label: 'Output tokens', value: (a?: ChatAnswer) => a?.token_usage?.output_tokens, format: measured },
    { label: 'Total tokens', value: sum, format: measured, chart: true },
    { label: 'Estimated cost (USD)', value: (a?: ChatAnswer) => a?.estimated_cost_usd ?? undefined, format: cost },
    { label: 'Evidence entries', value: (a?: ChatAnswer) => a?.evidence?.length, format: measured },
    { label: 'Citations', value: (a?: ChatAnswer) => a?.citations.length, format: measured },
    { label: 'Tool calls', value: (a?: ChatAnswer) => a?.tool_call_count, format: measured },
  ]
  const comparable = answers.every((answer) => answer && answer.status !== 'failed')
  return <section className="card comparison-metrics" aria-label="Performance comparison">
    <div className="panel-head"><h3>Performance comparison</h3><span className="muted">Differences use Standard as the baseline</span></div>
    <div className="table-scroll" tabIndex={0} role="region" aria-label="Performance metrics"><table><thead><tr><th scope="col">Metric</th><th scope="col">Standard RAG</th><th scope="col">Agentic RAG</th><th scope="col">Difference</th></tr></thead>
      <tbody><tr><th scope="row">Outcome</th>{both.map((mode) => {
        const response = responses[mode]
        const result = response?.answer
        return <td key={mode}>{response?.pending ? 'Processing' : response?.error || result?.status === 'failed' ? 'Failed' : result?.status === 'answered' ? 'Answered' : result ? 'Abstained' : 'Pending'}</td>
      })}<td>—</td></tr>
      {metrics.map(({ label, value, format, chart }) => {
        const [standard, agent] = answers.map(value)
        const maximum = Math.max(standard ?? 0, agent ?? 0)
        const delta = comparable && standard != null && agent != null && standard > 0 ? (agent / standard - 1) * 100 : undefined
        return <tr key={label}><th scope="row">{label}</th>{[standard, agent].map((v, i) => <td key={i}>
          {label === 'Tool calls' && i === 0 ? 'Not applicable' : v == null ? '—' : format(v)}
          {chart && comparable && v != null && maximum > 0 && <span className="metric-mini bar-track" aria-hidden="true"><span className={both[i]} style={{width: (v / maximum * 100) + '%'}} /></span>}
        </td>)}<td>{delta == null ? '—' : new Intl.NumberFormat(undefined, { signDisplay: 'exceptZero', maximumFractionDigits: 1 }).format(delta) + '%'}</td></tr>
      })}</tbody></table></div>
  </section>
}

function Answer({ answer, mode, onDetail }: { answer: ChatAnswer; mode: ChatMode; onDetail: OpenSource }) {
  const [copied, setCopied] = useState('')
  const [expanded, setExpanded] = useState<number>()
  const citationRows = useRef(new Map<number, HTMLElement>())
  const usage = answer.token_usage
  const citations = [...answer.citations].sort((a, b) => a.citation_id - b.citation_id)
  return <>
    {answer.status === 'insufficient_evidence' && <Notice>{answer.grounding_rejected ? 'Citations could not be verified' : answer.outside_document_scope ? 'Outside document scope' : answer.needs_clarification ? 'Clarification needed' : 'Insufficient evidence'}</Notice>}
    {answer.error && <Notice error>{answer.error.detail}</Notice>}
    {answer.answer && <><MarkdownAnswer text={answer.answer} onCitation={(id) => {
      const row = citationRows.current.get(id)
      if (row) { setExpanded(id); row.scrollIntoView({ block: 'nearest' }); row.querySelector('summary')?.focus({ preventScroll: true }) }
    }} />
      <div className="actions"><button className="text-button" onClick={async () => {
        try { await navigator.clipboard.writeText(answer.answer ?? ''); setCopied('Answer copied') }
        catch { setCopied('Could not copy. Select the answer text to copy it.') }
      }}><Icon name="copy" size={15} /> Copy answer</button><span role="status" className="muted">{copied}</span></div></>}
    {!!citations.length && <section className="citations" aria-label="Citations"><h4>Citations</h4>{citations.map((citation) =>
      <details key={citation.citation_id} open={expanded === citation.citation_id || undefined}
        ref={(element) => { if (element) citationRows.current.set(citation.citation_id, element); else citationRows.current.delete(citation.citation_id) }} className="source-card">
        <summary><span className="citation-id">{citation.citation_id}</span> <strong>{citation.filename}</strong> <span>· Page {citation.page_number}</span></summary>
        <Passage text={citation.excerpt} />
        <div className="result-foot"><span>Characters {citation.char_start}–{citation.char_end}</span><button className="text-button" onClick={() => onDetail(citation.document_id, { ...citation, expected_text: citation.excerpt })}>View source <Icon name="arrow" size={15} /></button></div>
      </details>)}</section>}
    <details className="insights">
      <summary><Icon name="evaluation" size={16} /> Execution insights <span>{latency(answer.total_ms ?? answer.response_ms)}</span></summary>
      <dl className="insight-grid">
        <div><dt>Mode</dt><dd>{chatModeLabel[mode]}</dd></div><div><dt>Model reported</dt><dd>{answer.model ?? 'Unavailable'}</dd></div>
        <div><dt>Retrieval</dt><dd>{latency(answer.retrieval_ms)}</dd></div><div><dt>Generation</dt><dd>{latency(answer.generation_ms)}</dd></div>
        <div><dt>Input tokens</dt><dd>{measured(usage?.input_tokens)}</dd></div><div><dt>Output tokens</dt><dd>{measured(usage?.output_tokens)}</dd></div>
        <div><dt>Evidence entries</dt><dd>{measured(answer.evidence?.length)}</dd></div><div><dt>Citations</dt><dd>{answer.citations.length}</dd></div>
        <div><dt>Tool calls</dt><dd>{mode === 'standard' ? 'Not applicable' : measured(answer.tool_call_count)}</dd></div><div><dt>Estimated cost (USD)</dt><dd>{cost(answer.estimated_cost_usd)}</dd></div>
        {!!answer.rewrite_ms && <div><dt>Query rewriting</dt><dd>{latency(answer.rewrite_ms)}</dd></div>}
      </dl>
      {!!answer.tools?.length && <ol className="tool-list" aria-label="Tool execution">{answer.tools.map((tool, index) =>
        <li key={index}><span className="tool-dot" /><div><strong>{index + 1}. {tool.name.replaceAll('_', ' ')}</strong><small>{tool.status} · {Math.round(tool.latency_ms)} ms{tool.top_k != null ? ' · top ' + tool.top_k : ''}{tool.evidence_count != null ? ' · ' + tool.evidence_count + ' evidence entries' : ''}</small></div></li>)}</ol>}
    </details>
  </>
}

export default function ChatPanel({ documents, compare = false, demo = false, aiPaused = false, onDetail }: {
  documents: DocumentSummary[]; compare?: boolean; demo?: boolean; aiPaused?: boolean; onDetail: OpenSource
}) {
  const [turns, setTurns] = useState<Turn[]>([])
  const [question, setQuestion] = useState('')
  const [documentId, setDocumentId] = useState('')
  const [mode, setMode] = useState<ChatMode>('standard')
  const [scopeNotice, setScopeNotice] = useState('')
  const [confirmClear, setConfirmClear] = useState(false)
  const [atBottom, setAtBottom] = useState(true)
  const conversation = useRef<string | undefined>(undefined)
  const scroll = useRef<HTMLDivElement>(null)
  const follow = useRef(true)
  const id = useRef(0)
  const composer = useRef<HTMLTextAreaElement>(null)
  const busy = turns.some((turn) => turn.modes.some((mode) => turn.responses[mode]?.pending))
  const available = compare ? documents.filter((document) => document.indexing_status === 'indexed') : documents
  const selected = available.find((document) => document.id === documentId)
  const unavailableScope = !!documentId && !selected

  useEffect(() => {
    if (follow.current && scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight
  }, [turns])

  function resetConversation() {
    setTurns([])
    setQuestion('')
    setConfirmClear(false)
    setScopeNotice('')
    conversation.current = undefined
    follow.current = true
    setAtBottom(true)
    composer.current?.focus()
  }

  function update(turn: Turn, mode: ChatMode, response: ResponseState) {
    setTurns((items) => items.map((item) => item.id === turn.id
      ? { ...item, responses: replaceMode(item.responses, mode, response) } : item))
  }
  async function send(turn: Turn, chosen: ChatMode) {
    update(turn, chosen, { pending: true })
    try { update(turn, chosen, { answer: await askQuestion(turn.question, turn.documentId, chosen, turn.context) }) }
    catch (error) { update(turn, chosen, { error: message(error, 'Could not reach the answer service. Try again.') }) }
  }
  function start(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!question.trim() || busy || unavailableScope || aiPaused) return
    let context: ConversationContext | undefined
    if (!compare) {
      conversation.current ??= crypto.randomUUID()
      const history = turns.flatMap((previous) => {
        const response = previous.responses[previous.modes[0]]?.answer
        return response?.answer && (response.status === 'answered' || response.needs_clarification) ? [{
          question: previous.question.slice(0, 1000), answer: response.answer.slice(0, 1200),
        }] : []
      }).slice(demo ? -2 : -4)
      context = { conversation_id: conversation.current, history }
    }
    const turn: Turn = {
      id: id.current++, question: question.trim(), documentId: selected?.id ?? '',
      documentName: selected?.filename ?? 'All documents', modes: compare ? both : [mode], responses: {}, context,
    }
    setQuestion('')
    setTurns((items) => compare ? [turn, ...items] : [...items, turn].slice(-40))
    if (compare && demo) {
      for (const chosen of turn.modes) update(turn, chosen, { pending: true })
      void compareDemo(turn.question, turn.documentId).then((result) => {
        for (const chosen of turn.modes) update(turn, chosen, result[chosen])
      }).catch((error) => {
        for (const chosen of turn.modes) update(turn, chosen, { error: message(error, 'Could not complete the comparison.') })
      })
    } else {
      for (const chosen of turn.modes) void send(turn, chosen)
    }
  }

  const questionForm = <form className="card composer" onSubmit={start}>
      <label className="field"><span>Question</span><textarea ref={composer} rows={3} maxLength={demo ? 1000 : 2000} value={question} placeholder="What would you like to know about your documents?" onChange={(event) => setQuestion(event.target.value)} /></label>
      <div className="composer-options">
        {!compare && <label className="field"><span>Retrieval mode</span><select aria-label="Retrieval mode" className={'mode-select ' + mode} value={mode} disabled={busy} onChange={(event) => {
          setMode(event.target.value === 'agent' ? 'agent' : 'standard')
        }}><option value="standard">Standard RAG</option><option value="agent">Agentic RAG</option></select></label>}
        <label className="field"><span>Document scope</span><select value={documentId} disabled={busy} onChange={(event) => {
          setDocumentId(event.target.value)
          if (!compare) setScopeNotice('Scope updated. The next answer will use the newly selected documents.')
        }}><option value="">All documents</option>{unavailableScope && <option value={documentId} disabled>Document unavailable</option>}{available.map((document) => <option key={document.id} value={document.id}>{document.filename}</option>)}</select></label>
        {compare && <div className="mode-pills"><span className="pill mode standard">Standard RAG</span><span className="pill mode agent">Agentic RAG</span></div>}
        <button className="button primary" type="submit" disabled={busy || !question.trim() || unavailableScope || aiPaused}>{compare ? 'Compare both' : 'Send question'} <Icon name={compare ? 'comparison' : 'send'} size={17} /></button>
      </div>
      <p className="composer-note">{compare ? 'Both modes receive the same standalone question and scope.' : 'Follow-ups use this tab’s conversation. Each answer retrieves fresh evidence from the selected scope.'}</p>
      {unavailableScope ? <Notice error>The selected document is unavailable. Choose a new scope to continue.</Notice> : scopeNotice && <p className="composer-note" role="status">{scopeNotice}</p>}
    </form>

  return <div className={compare ? 'chat-workspace' : 'chat-workspace conversation-workspace'}>
    <div className="page-head"><h1>{compare ? 'RAG Comparison' : 'AI Assistant'}</h1><p>{compare ? 'Send one question to both modes and compare their evidence and execution.' : 'Ask a question and inspect the source behind the answer.'}</p></div>
    {!compare && <div className="actions conversation-actions"><button className="button small" disabled={busy} onClick={() => turns.length ? setConfirmClear(true) : resetConversation()}>New chat</button></div>}
    {compare && questionForm}
    <div className="chat-scroll" ref={scroll} tabIndex={compare ? undefined : 0} aria-label={compare ? undefined : 'Conversation messages'} onScroll={(event) => {
      const area = event.currentTarget
      follow.current = area.scrollHeight - area.scrollTop - area.clientHeight < 70
      setAtBottom(follow.current)
    }}>
    {!turns.length && <div className="card"><Empty icon={compare ? 'comparison' : 'assistant'} title={compare ? 'Compare the same question' : 'Start with a document question'}>
      <p>{aiPaused ? 'Live AI is paused. You can still search documents and explore the Evaluation workspace.' : compare ? 'Each mode reports its own citations, latency and outcome.' : 'Name the topic and ask a question the selected documents can answer.'}</p>
    </Empty></div>}
    <ol className="turns" aria-label={compare ? 'Comparison history' : 'Conversation'}>
      {turns.map((turn) => <li key={turn.id}>
        <div className="user-message"><p>{turn.question}</p><small>{turn.documentName}</small></div>
        {compare && <ComparisonMetrics responses={turn.responses} />}
        <div className={compare ? 'comparison-grid' : 'answer-grid'}>{turn.modes.map((chosen) => {
          const response = turn.responses[chosen]
          return <article className={'card answer-panel ' + chosen} key={chosen}>
            <div className="answer-header"><span className="icon-tile"><Icon name={chosen === 'agent' ? 'logo' : 'search'} size={18} /></span><h3>{chatModeLabel[chosen]}</h3>{response?.answer && <span className="pill">{response.answer.status === 'answered' ? 'Answered' : response.answer.status === 'failed' ? 'Failed' : 'Abstained'}</span>}</div>
            {(!response || response.pending) && <Loading label="Finding evidence and preparing a response…" />}
            {response?.error && <Notice error>{response.error}</Notice>}
            {response?.answer && <Answer key={chosen + ':answer'} answer={response.answer} mode={chosen} onDetail={onDetail} />}
            {(response?.error || response?.answer?.status === 'failed') && <button className="button small" disabled={busy} onClick={() => void send(turn, chosen)}>Retry {chatModeLabel[chosen]}</button>}
          </article>
        })}</div>
      </li>)}
    </ol>
    {!compare && !atBottom && <button className="button small jump-bottom" onClick={() => { follow.current = true; if (scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight; setAtBottom(true) }}>Latest message ↓</button>}
    </div>
    {!compare && questionForm}
    {confirmClear && <Dialog title="Start a new chat?" onClose={() => setConfirmClear(false)}><p>This resets the messages and follow-up context in this tab. Uploaded documents stay in the library.</p><div className="actions dialog-actions"><button className="button" onClick={() => setConfirmClear(false)}>Cancel</button><button className="button destructive" onClick={resetConversation}>Start new chat</button></div></Dialog>}
  </div>
}


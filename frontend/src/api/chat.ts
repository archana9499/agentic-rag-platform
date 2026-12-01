import { apiBaseUrl } from './base'

export type ChatMode = 'standard' | 'agent'

export const chatModeLabel: Record<ChatMode, string> = {
  standard: 'Standard RAG',
  agent: 'Agentic RAG',
}

export interface Citation {
  citation_id: number
  document_id: string
  filename: string
  page_number: number
  chunk_index: number | null
  char_start: number
  char_end: number
  excerpt: string
}

export interface ChatAnswer {
  status: 'answered' | 'insufficient_evidence' | 'failed'
  answer: string | null
  citations: Citation[]
  retrieval_ms: number
  generation_ms: number
  total_ms?: number
  model?: string
  needs_clarification?: boolean
  grounding_rejected?: boolean
  outside_document_scope?: boolean
  rewrite_ms?: number
  estimated_cost_usd?: number | null
  token_usage?: { input_tokens?: number; output_tokens?: number } | null
  evidence?: unknown[]
  response_ms: number
  tools?: { name: string; status: string; latency_ms: number; top_k?: number | null; evidence_count?: number | null }[]
  tool_call_count?: number
  error?: { code: string; detail: string } | null
}

export interface ConversationContext {
  conversation_id: string
  history: { question: string; answer: string }[]
}

export async function compareDemo(question: string, documentId: string): Promise<Record<ChatMode, { answer?: ChatAnswer; error?: string }>> {
  const started = performance.now()
  const response = await fetch(`${apiBaseUrl}/api/v1/agent/compare`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ question, document_ids: documentId ? [documentId] : undefined }),
  })
  const body = await response.json()
  if (!response.ok) throw new Error(typeof body?.detail === 'string' ? body.detail : 'The comparison could not be completed.')
  for (const mode of ['standard', 'agent'] as const) {
    const answer = body[mode]?.answer
    if (answer) answer.response_ms = answer.total_ms ?? performance.now() - started
  }
  return body
}

export async function askQuestion(question: string, documentId: string, mode: ChatMode, context?: ConversationContext): Promise<ChatAnswer> {
  const path = mode === 'agent' ? '/api/v1/agent/chat' : '/api/v1/chat'
  const started = performance.now()
  const response = await fetch(`${apiBaseUrl}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ question, document_ids: documentId ? [documentId] : undefined, ...context }),
  })
  const body = await response.json().catch(() => null)
  if (!response.ok && !(mode === 'agent' && body?.status === 'failed')) {
    throw new Error(typeof body?.detail === 'string' ? body.detail : 'The question could not be processed.')
  }
  if (!body) throw new Error('The server returned an invalid answer.')
  return { ...body, response_ms: performance.now() - started }
}

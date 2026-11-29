import { apiBaseUrl } from './base'

export interface DocumentSummary {
  id: string
  filename: string
  sha256: string
  size_bytes: number
  page_count: number
  chunk_count: number
  pages_without_text: number[]
  chunk_size: number
  chunk_overlap: number
  created_at: string
  indexing_status: 'pending' | 'indexing' | 'indexed' | 'failed'
  indexing_error: string | null
  indexed_chunk_count: number
  read_only?: boolean
}

async function request(path: string, options?: RequestInit): Promise<Response> {
  const response = await fetch(`${apiBaseUrl}/documents${path}`, options)
  if (response.ok) return response

  const body = await response.json().catch(() => null)
  const detail = body?.detail
  if (typeof detail === 'string') throw new Error(detail)
  if (typeof detail?.message === 'string') throw new Error(detail.message)
  throw new Error(`Document request failed (HTTP ${response.status}).`)
}

export async function listDocuments(signal?: AbortSignal): Promise<DocumentSummary[]> {
  return (await request('', { signal })).json()
}

export interface DocumentChunk {
  page_number: number
  chunk_index: number
  char_start: number
  char_end: number
  text: string
}

export interface DocumentDetail extends DocumentSummary {
  chunk_offset: number
  chunks: DocumentChunk[]
}

export interface SourceLocation {
  document_id: string
  page_number: number
  chunk_index: number | null
  char_start: number
  char_end: number
  expected_text?: string
}

export async function getDocument(id: string, offset: number, limit: number, signal: AbortSignal, source?: SourceLocation): Promise<DocumentDetail> {
  const coordinates = source && source.chunk_index !== null
    ? `&page_number=${source.page_number}&chunk_index=${source.chunk_index}` : ''
  return (await request(`/${encodeURIComponent(id)}?chunk_offset=${offset}&chunk_limit=${limit}${coordinates}`, { signal })).json()
}

export async function verifyIndex(id: string): Promise<{ verified: boolean; status: string; detail: string; point_count: number | null }> {
  return (await request(`/${encodeURIComponent(id)}/index/verification`)).json()
}

export async function getSourcePage(id: string, page: number, signal: AbortSignal): Promise<{ text: string; truncated: boolean }> {
  return (await request(`/${encodeURIComponent(id)}/pages/${page}`, { signal })).json()
}

export async function uploadDocument(file: File): Promise<DocumentSummary> {
  const body = new FormData()
  body.append('file', file)
  return (await request('', { method: 'POST', body })).json()
}

export async function deleteDocument(id: string): Promise<void> {
  await request(`/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

export async function indexDocument(id: string, force = false): Promise<DocumentSummary> {
  return (await request(`/${encodeURIComponent(id)}/index${force ? '?force=true' : ''}`, { method: 'POST' })).json()
}

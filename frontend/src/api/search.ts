import { apiBaseUrl } from './base'

export interface SearchHit {
  document_id: string
  filename: string
  page_number: number
  chunk_index: number
  char_start: number
  char_end: number
  text: string
  score: number
}

export async function searchDocuments(query: string, documentId: string): Promise<SearchHit[]> {
  const response = await fetch(`${apiBaseUrl}/api/search`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query, document_ids: documentId ? [documentId] : undefined }),
  })
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw new Error(typeof body?.detail === 'string' ? body.detail : `Search failed (HTTP ${response.status}).`)
  }
  const body: { results: SearchHit[] } = await response.json()
  return body.results
}

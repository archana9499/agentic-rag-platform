export const pages = ['overview', 'documents', 'search', 'assistant', 'comparison', 'evaluation'] as const
export type Page = typeof pages[number]
export const pageLabel: Record<Page | 'report', string> = {
  overview: 'Overview', documents: 'Documents', search: 'Semantic Search',
  assistant: 'AI Assistant', comparison: 'RAG Comparison', evaluation: 'Evaluation',
  report: 'Technical Report',
}
export function pageFromHash(hash: string): Page | 'report' {
  if (hash === '#evaluation/report') return 'report'
  const match = hash.slice(1)
  return pages.find((page) => page === match) ?? 'overview'
}


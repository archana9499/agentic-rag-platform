import { apiBaseUrl } from './base'

export interface HealthResponse {
  status: 'ok'
}

export async function getHealth(signal: AbortSignal): Promise<HealthResponse> {
  const response = await fetch(`${apiBaseUrl}/health`, { signal })
  if (!response.ok) {
    throw new Error(`Health check returned HTTP ${response.status}.`)
  }

  const data: unknown = await response.json()
  if (typeof data !== 'object' || data === null || !('status' in data) || data.status !== 'ok') {
    throw new Error('Unexpected health response.')
  }

  return { status: data.status }
}

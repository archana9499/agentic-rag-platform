import { useEffect, useState } from 'react'
import { getHealth } from './api/health'

type HealthState = 'checking' | 'online' | 'unavailable'

const labels: Record<HealthState, string> = {
  checking: 'Checking API connection',
  online: 'API online',
  unavailable: 'API unavailable',
}

export default function HealthStatus() {
  const [health, setHealth] = useState<HealthState>('checking')
  const [check, setCheck] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    const timeout = window.setTimeout(() => {
      controller.abort()
      setHealth('unavailable')
    }, 5000)

    getHealth(controller.signal)
      .then(() => {
        if (!controller.signal.aborted) setHealth('online')
      })
      .catch(() => {
        if (!controller.signal.aborted) setHealth('unavailable')
      })
      .finally(() => window.clearTimeout(timeout))

    return () => {
      window.clearTimeout(timeout)
      controller.abort()
    }
  }, [check])

  return (
    <div className="health">
      <p role="status" data-state={health}>{labels[health]}</p>
      {health === 'unavailable' && (
        <button type="button" onClick={() => {
          setHealth('checking')
          setCheck((previous) => previous + 1)
        }}>
          Check again
        </button>
      )}
    </div>
  )
}

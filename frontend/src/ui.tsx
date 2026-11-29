import { useEffect, useRef } from 'react'
import type { ReactNode } from 'react'

const paths = {
  logo: 'M12 2l2.6 7.4L22 12l-7.4 2.6L12 22l-2.6-7.4L2 12l7.4-2.6L12 2z',
  overview: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  documents: 'M7 3h8l4 4v14H7a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z M14 3v5h5 M8 13h8 M8 17h6',
  search: 'M16.5 16.5 21 21 M19 11a8 8 0 1 1-16 0 8 8 0 0 1 16 0z',
  assistant: 'M3 5h18v12H9l-5 4v-4H3z M8 11h.01 M12 11h.01 M16 11h.01',
  comparison: 'M3 5h18v14H3z M12 5v14 M6 9h3 M15 9h3 M6 13h3 M15 13h3',
  evaluation: 'M3 3v18h18 M7 16v-4 M12 16V7 M17 16V4',
  menu: 'M4 6h16 M4 12h16 M4 18h16',
  collapse: 'M3 4h18v16H3z M9 4v16 M16 9l-3 3 3 3',
  moon: 'M21 13a9 9 0 0 1-10-10 9 9 0 1 0 10 10z',
  sun: 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z M12 2v3 M12 19v3 M2 12h3 M19 12h3 M5 5l2 2 M17 17l2 2 M5 19l2-2 M17 7l2-2',
  arrow: 'M4 12h15 M13 6l6 6-6 6',
  upload: 'M12 16V4 M7 9l5-5 5 5 M4 16v4h16v-4',
  layers: 'M12 3l9 5-9 5-9-5 9-5z M3 12l9 5 9-5 M3 16l9 5 9-5',
  check: 'M5 12l4 4L19 6',
  trash: 'M3 6h18 M9 6V3h6v3 M6 6l1 15h10l1-15 M10 10v7 M14 10v7',
  close: 'M6 6l12 12 M18 6 6 18',
  send: 'M3 3l18 9-18 9 4-9-4-9z M7 12h14',
  copy: 'M8 8h12v12H8z M16 8V4H4v12h4',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z M12 7v5l3 2',
} as const
export type IconName = keyof typeof paths
export function Icon({ name, size = 20 }: { name: IconName; size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name]} /></svg>
}

export function Empty({ icon, title, children }: { icon: IconName; title: string; children?: ReactNode }) {
  return <div className="empty"><span className="icon-tile"><Icon name={icon} size={24} /></span><h3>{title}</h3>{children}</div>
}

export function Notice({ children, error = false }: { children: ReactNode; error?: boolean }) {
  return <div className={error ? 'notice error' : 'notice'} role={error ? 'alert' : 'status'}>{children}</div>
}

export function Loading({ label }: { label: string }) {
  return <div className="loading" role="status"><span className="spinner" />{label}</div>
}

export function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = dialog.current
    if (element && !element.open) element.showModal()
    return () => { if (element?.open) element.close() }
  }, [])
  return <dialog ref={dialog} aria-label={title} onCancel={(event) => { event.preventDefault(); onClose() }}>
    <header className="panel-head"><h2>{title}</h2><button className="icon-button" aria-label="Close dialog" onClick={onClose}><Icon name="close" /></button></header>
    {children}
  </dialog>
}

export function message(error: unknown, fallback: string) {
  return error instanceof Error && !(error instanceof TypeError) ? error.message : fallback
}

export function formatBytes(value: number) {
  if (value < 1024) return value + ' B'
  return value < 1048576 ? (value / 1024).toFixed(1) + ' KB' : (value / 1048576).toFixed(1) + ' MB'
}
export const number = new Intl.NumberFormat()


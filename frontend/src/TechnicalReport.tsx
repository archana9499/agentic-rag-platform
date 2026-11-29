import { Fragment, useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import { Loading, Notice } from './ui'

const root = '/research/'
const reportFile = root + 'development-experimental-report.md'
const divider = /^\|\s*:?-{3,}/

function linkFor(path: string) {
  if (/^assets\/[a-z0-9-]+\.png$/.test(path)) return root + path
  if (path === '../README.md#architecture') return '#overview'
  return undefined
}

function inline(line: string): ReactNode {
  return line.split(/(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\([^)]*\))/g).map((token, i) => {
    if (token.startsWith('**')) return <strong key={i}>{token.slice(2, -2)}</strong>
    if (token.startsWith('`')) return <code key={i}>{token.slice(1, -1)}</code>
    const link = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(token)
    if (!link) return <Fragment key={i}>{token}</Fragment>
    const href = linkFor(link[2])
    return href ? <a key={i} href={href}>{link[1]}</a> : <Fragment key={i}>{link[1]}</Fragment>
  })
}

const cells = (line: string) => line.slice(1, -1).split('|').map((value) => value.trim())
const startsBlock = (line: string) => /^(#{1,4} |[-*] |\d+\. |```|\||!\[)/.test(line)

export function reportBlocks(markdown: string) {
  const lines = markdown.replace(/\r\n/g, '\n').split('\n')
  const blocks = []
  for (let i = 0; i < lines.length;) {
    const start = i
    const line = lines[i++].trim()
    if (!line) continue
    const heading = /^(#{1,4}) (.+)$/.exec(line)
    const picture = /^!\[([^\]]+)\]\(([^)]+)\)$/.exec(line)
    if (heading) {
      const Tag = (['h1', 'h2', 'h3', 'h4'] as const)[heading[1].length - 1]
      blocks.push(<Tag key={start}>{inline(heading[2])}</Tag>)
    } else if (picture) {
      const src = linkFor(picture[2])
      if (src) blocks.push(<figure key={start}><img src={src} alt={picture[1]} loading="lazy" /></figure>)
    } else if (line.startsWith('```')) {
      const code = []
      while (i < lines.length && !lines[i].startsWith('```')) code.push(lines[i++])
      i++
      blocks.push(<pre key={start}><code>{code.join('\n')}</code></pre>)
    } else if (line.startsWith('|') && divider.test(lines[i] ?? '')) {
      const title = cells(line)
      const rows = []
      i++
      while (i < lines.length && lines[i].trim().startsWith('|')) rows.push(cells(lines[i++].trim()))
      blocks.push(<div className="table-scroll" role="region" aria-label="Report table" tabIndex={0} key={start}><table><thead><tr>{title.map((word, j) => <th scope="col" key={j}>{inline(word)}</th>)}</tr></thead><tbody>
        {rows.map((row, j) => <tr key={j}>{row.map((value, k) => <td key={k}>{inline(value)}</td>)}</tr>)}
      </tbody></table></div>)
    } else if (/^([-*]|\d+\.) /.test(line)) {
      const ordered = /^\d/.test(line)
      const pattern = ordered ? /^\d+\. / : /^[-*] /
      const List = ordered ? 'ol' : 'ul'
      const items = [line.replace(pattern, '')]
      while (i < lines.length && pattern.test(lines[i])) items.push(lines[i++].replace(pattern, ''))
      blocks.push(<List key={start}>{items.map((item,j) => <li key={j}>{inline(item)}</li>)}</List>)
    } else {
      const paragraph = [line]
      while (i < lines.length && lines[i].trim() && !startsBlock(lines[i])) paragraph.push(lines[i++].trim())
      blocks.push(<p key={start}>{inline(paragraph.join(' '))}</p>)
    }
  }
  return blocks
}

export default function TechnicalReport() {
  const [markdown, setMarkdown] = useState<string>()
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    fetch(reportFile, { signal: controller.signal }).then((response) => {
      if (!response.ok) throw new Error()
      return response.text()
    }).then(setMarkdown).catch(() => { if (!controller.signal.aborted) setFailed(true) })
    return () => controller.abort()
  }, [])
  return <>
    <div className="actions"><a className="button small" href="#evaluation">← Back to Evaluation</a><a className="text-button" href={reportFile} download>Download Markdown</a></div>
    <article className="card technical-report">
      {failed ? <Notice error>The technical report could not load.</Notice> : markdown ? reportBlocks(markdown) : <Loading label="Loading technical report…" />}
    </article>
  </>
}


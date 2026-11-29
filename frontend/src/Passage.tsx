import { Fragment } from 'react'

export function sliceCharacters(text: string, start: number, end: number) {
  return Array.from(text).slice(start, end).join('')
}

export function readablePassage(text: string) {
  return text.trim().split(/\n\s*\n/).map((paragraph) => paragraph.replace(/\s+/g, ' ')).join('\n\n')
}

export function Passage({ text }: { text: string }) {
  return <><p className="excerpt">{readablePassage(text)}</p>
    {readablePassage(text) !== text && <details className="raw-text"><summary>Raw extracted text</summary><pre className="excerpt">{text}</pre></details>}
  </>
}

export function MarkdownAnswer({ text, onCitation }: { text: string; onCitation: (id: number) => void }) {
  function inline(value: string) {
    return value.split(/(\[\d+\]|\*\*[^*\n]+\*\*|\*[^*\n]+\*|`[^`\n]+`)/g).map((part, index) => {
      if (/^\[\d+\]$/.test(part)) return <button type="button" className="inline-citation" key={index} onClick={() => onCitation(Number(part.slice(1, -1)))} aria-label={'Open citation ' + part}>{part}</button>
      if (part.startsWith('**') && part.endsWith('**')) return <strong key={index}>{inline(part.slice(2,-2))}</strong>
      if (part.startsWith('*') && part.endsWith('*')) return <em key={index}>{inline(part.slice(1,-1))}</em>
      if (part.startsWith('`') && part.endsWith('`')) return <code key={index}>{part.slice(1,-1)}</code>
      return <Fragment key={index}>{part}</Fragment>
    })
  }
  const listItem = /^(?:[-*+] |\d+\. )/
  const lines = text.replace(/\r\n/g, '\n').split('\n')
  const blocks = []
  for (let index = 0; index < lines.length;) {
    const line = lines[index]
    if (!line.trim()) { index++; continue }
    const heading = /^#{1,6}\s+(.+)$/.exec(line)
    if (heading) { blocks.push(<h4 key={index}>{inline(heading[1])}</h4>); index++; continue }
    if (listItem.test(line)) {
      const List = /^\d/.test(line) ? 'ol' : 'ul'
      const start = index
      const items = []
      while (index < lines.length && listItem.test(lines[index]) && (/^\d/.test(lines[index]) === (List === 'ol'))) {
        items.push(<li key={index}>{inline(lines[index].replace(listItem, ''))}</li>)
        index++
      }
      blocks.push(<List key={start}>{items}</List>)
      continue
    }
    const start = index
    const paragraph = [line]
    index++
    while (index < lines.length && lines[index].trim() && !listItem.test(lines[index]) && !/^#{1,6}\s/.test(lines[index])) paragraph.push(lines[index++])
    blocks.push(<p key={start}>{inline(paragraph.join(' '))}</p>)
  }
  return <div className="answer-copy markdown-answer">{blocks}</div>
}


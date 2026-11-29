import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { pages, pageFromHash } from '../src/navigation.ts'
import { runs, measures } from '../src/evaluationData.ts'
import { replaceMode } from '../src/turnResponses.ts'
import { createServer } from 'vite'
import { renderToStaticMarkup } from 'react-dom/server'

test('workspace deep links resolve and unknown locations fall back to Overview', () => {
  for (const page of pages) assert.equal(pageFromHash('#' + page), page)
  assert.equal(pageFromHash('#missing'), 'overview')
  assert.equal(pageFromHash(''), 'overview')
  assert.equal(pageFromHash('#evaluation/report'), 'report')
})

test('retry or failure in either comparison lane preserves the other lane', () => {
  const success = { answer: 'fixture answer' }
  const responses = { standard: success, agent: { pending: true } }
  const failure = replaceMode(responses, 'agent', { error: 'fixture failure' })
  assert.equal(failure.standard, success)
  assert.deepEqual(failure.agent, { error: 'fixture failure' })
  assert.equal(replaceMode(failure, 'agent', { pending: true }).standard, success)
})

test('technical report renders tables, literal HTML and allowlisted images', async (t) => {
  const vite = await createServer({ server: { middlewareMode: true, hmr: false }, appType: 'custom' })
  t.after(() => vite.close())
  const { reportBlocks } = await vite.ssrLoadModule('/src/TechnicalReport.tsx')
  const document = [
    '# Report', '', '| Metric | Value |', '| --- | --- |', '| A | B |', '',
    '![Supported](assets/development-execution.png)', '![Blocked](https://example.test/image.png)',
    '', '<script>alert(1)</script>',
  ].join('\n')
  const html = renderToStaticMarkup(reportBlocks(document))
  assert.match(html, /<h1>Report<\/h1>/)
  assert.match(html, /<table>/)
  assert.match(html, /\/research\/assets\/development-execution\.png/)
  assert.match(html, /&lt;script&gt;/)
  assert.doesNotMatch(html, /example\.test|<script>/)
})

test('evaluation outcomes and coverage match the public report', async () => {
  const report = await readFile(new URL('../../docs/development-experimental-report.md', import.meta.url), 'utf8')
  assert.equal(await readFile(new URL('../public/research/development-experimental-report.md', import.meta.url), 'utf8'), report)
  const orderedOutcomes = runs.map((run) => [run.answered, run.abstained, run.failed].join(' / '))
  assert.ok(report.includes('| Answered / abstained / failed | ' + orderedOutcomes.join(' | ') + ' |'))
  for (const metric of measures) {
    for (const subset of ['matched', 'applicable']) {
      assert.ok(report.includes('| ' + metric.label + ' | ' + metric[subset].join(' | ') + ' |'), metric.label)
    }
  }
})

test('live workspace adapters target existing routes and propagate errors', async (t) => {
  const vite = await createServer({ server: { middlewareMode: true, hmr: false }, appType: 'custom' })
  t.after(() => vite.close())
  const chat = await vite.ssrLoadModule('/src/api/chat.ts')
  const documents = await vite.ssrLoadModule('/src/api/documents.ts')
  const search = await vite.ssrLoadModule('/src/api/search.ts')
  const requests = []
  const chatBodies = []
  t.mock.method(globalThis, 'fetch', async (input, options) => {
    const url = new URL(input)
    requests.push([url.pathname + url.search, options?.method ?? 'GET'])
    if (url.pathname === '/api/v1/agent/compare') {
      chatBodies.push(JSON.parse(options.body))
      return Response.json({ standard: { answer: { total_ms: 80 } }, agent: { error: 'Agent unavailable' } })
    }
    if (url.pathname.endsWith('/chat')) chatBodies.push(JSON.parse(options.body))
    if (url.pathname === '/api/v1/chat') return Response.json({ detail: 'Standard unavailable' }, { status: 503 })
    if (url.pathname === '/api/v1/agent/chat') return Response.json({ status: 'failed', error: { detail: 'Agent unavailable' } }, { status: 503 })
    if (url.pathname === '/api/search') return Response.json({ results: [{ char_start: 7, char_end: 12 }] })
    if (options?.method === 'DELETE') return new Response(null, { status: 204 })
    return Response.json({ id: 'fixture' })
  })
  const answer = await Promise.allSettled([
    chat.askQuestion('Fixture?', 'fixture', 'standard'), chat.askQuestion('Fixture?', 'fixture', 'agent'),
  ])
  assert.equal(answer[0].reason.message, 'Standard unavailable')
  assert.equal(answer[1].value.error.detail, 'Agent unavailable')
  const comparison = await chat.compareDemo('Fixture?', 'fixture')
  assert.equal(comparison.standard.answer.response_ms, 80)
  assert.equal(comparison.agent.error, 'Agent unavailable')
  assert.equal((await search.searchDocuments('fixture', 'fixture'))[0].char_start, 7)
  await documents.uploadDocument(new File(['fixture'], 'fixture.pdf'))
  await documents.indexDocument('fixture')
  await documents.getDocument('fixture', 10, 10, new AbortController().signal, { page_number: 12, chunk_index: 3 })
  await documents.verifyIndex('fixture')
  await documents.deleteDocument('fixture')
  assert.deepEqual(chatBodies, [
    { question: 'Fixture?', document_ids: ['fixture'] }, { question: 'Fixture?', document_ids: ['fixture'] },
    { question: 'Fixture?', document_ids: ['fixture'] },
  ])
  assert.deepEqual(requests, [
    ['/api/v1/chat', 'POST'], ['/api/v1/agent/chat', 'POST'], ['/api/v1/agent/compare', 'POST'], ['/api/search', 'POST'],
    ['/documents', 'POST'], ['/documents/fixture/index', 'POST'],
    ['/documents/fixture?chunk_offset=10&chunk_limit=10&page_number=12&chunk_index=3', 'GET'],
    ['/documents/fixture/index/verification', 'GET'], ['/documents/fixture', 'DELETE'],
  ])
})


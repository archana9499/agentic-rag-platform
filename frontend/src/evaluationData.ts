// Public aggregate evidence only. Source: docs/development-experimental-report.md.
export const runs = [
  { name: 'Standard', accent: 'standard', answered: 11, abstained: 5, failed: 0, turn: 0, citation: 0, sends: 16, tools: 0, successfulTools: 0, search: 0, pages: 0, chunks: 0, latency: [3.375, 1.206, 35.886], input: 22546, output: 1025, cost: 0.0106584 },
  { name: 'Original Agentic', accent: 'baseline', answered: 6, abstained: 0, failed: 10, turn: 6, citation: 4, sends: 72, tools: 62, successfulTools: 61, search: 19, pages: 39, chunks: 4, latency: [5.141, 5.430, 9.509], input: 195972, output: 3766, cost: 0.0844144 },
  { name: 'Amended Agentic', accent: 'agent', answered: 9, abstained: 1, failed: 6, turn: 0, citation: 6, sends: 61, tools: 45, successfulTools: 45, search: 17, pages: 26, chunks: 2, latency: [5.846, 5.206, 14.712], input: 161682, output: 3829, cost: 0.0707992 },
] as const

export const measures = [
  { label: 'First-search hit@5', matched: ['60%', '80%', '80%'], applicable: ['64.3%', '80.0%', '55.6%'] },
  { label: 'First-search MRR', matched: ['0.467', '0.480', '0.490'], applicable: ['0.458', '0.480', '0.383'] },
  { label: 'First-search full-span coverage', matched: ['18%', '28%', '28%'], applicable: ['35.0%', '28.0%', '21.1%'] },
  { label: 'First-search overlap fraction', matched: ['16%', '16%', '16%'], applicable: ['15.7%', '16.0%', '11.1%'] },
  { label: 'Final citation document coverage', matched: ['70%', '90%', '90%'], applicable: ['67.9%', '90.0%', '94.4%'] },
  { label: 'Final citation page coverage', matched: ['70%', '80%', '80%'], applicable: ['64.3%', '80.0%', '55.6%'] },
  { label: 'Final citation full-span coverage', matched: ['18%', '68%', '60%'], applicable: ['35.0%', '68.0%', '44.4%'] },
] as const


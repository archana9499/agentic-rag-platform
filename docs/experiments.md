# Phase 7A experiment protocol

This guide records the Phase 7A preparation workflow. The approved corpus and benchmark were subsequently frozen. See the [development report](development-experimental-report.md) for the executed protocol and results.

## 1. Import the authorized corpus

Put source PDFs under `experiments/private/pdfs/` or another private directory. Create `experiments/private/sources.json` as an array with `id`, `filename`, `source`, `license`, and `privacy` for each PDF. Privacy is one of `public`, `restricted`, or `private`. Check that the license and processing permissions cover sending evidence to the chosen provider. The tool resolves plain filenames inside the supplied folder and verifies PDF SHA-256, physical page count, and basic PDF validity. Preserve the original bytes and pin the corpus version.

```powershell
$env:PYTHONPATH = (Resolve-Path backend).Path
$Python = 'backend/.venv/Scripts/python.exe'
$Corpus = 'experiments/private/corpus.json'
$PdfRoot = 'experiments/private/pdfs'
& $Python -m experiments.prepare import --input experiments/private/sources.json --pdf-root $PdfRoot --manifest $Corpus --version corpus-v1
& $Python -m experiments.prepare validate --pdf-root $PdfRoot --manifest $Corpus
& $Python -m experiments.prepare prepare --pdf-root $PdfRoot --manifest $Corpus
```

The last command ingests into isolated SQLite storage without contacting a model. Run indexed preparation sequentially for each configuration.

## 2. Draft, review, and approve

```powershell
& $Python -m experiments.prepare propose --pdf-root $PdfRoot --manifest $Corpus --version questions-v1 --output experiments/private/review.json
# Edit review.json after independent review of source pages, answers, and evidence.
& $Python -m experiments.prepare approve --manifest $Corpus --input experiments/private/review.json --output experiments/private/approved.json --official
```

Proposals use real excerpts and simple question templates. Every proposal starts as a draft with unverified evidence and no expected answer. Reviewers can edit all draft fields, correct the document scope or exact span, and record why they rejected a question with `review_status: "rejected"`. Confirm that evidence supports the answer and is consistent with other evidence in the scoped documents. Reject contradictory, missing, or unverifiable examples. Semantic contradiction and unanswerability require human review. For approved rows, set `review_status` to `human_reviewed`, add a review note, and mark each exact evidence span `verified`. Unanswerable questions have no expected answer and no positive spans. Approval checks PDF hashes, exact page spans, scope, versions, and the official distribution.

| Category key | Required count |
| --- | ---: |
| factual | 12 |
| multi_page | 8 |
| multi_document | 8 |
| ambiguous | 6 |
| long_document | 6 |
| insufficient_evidence | 5 |
| agent_tools | 5 |

Evidence identity is PDF SHA-256, physical page, and start-inclusive/end-exclusive offsets in normalized extracted text. It survives rechunking. The manifest maps human-friendly document IDs to the hashes used by the dataset.

## 3. Prepare the controlled indexes

Use [matrix.json](../experiments/matrix.json). Hold the corpus, dataset, model, prompts, score threshold, and judge settings fixed. Experiment A varies chunk size and overlap at k=5. Experiment B uses the 500/100 index at k=3, 5, and 8. Experiment C compares modes within a paired run on the same questions and scope. Reuse the A baseline run when its settings match B and C. Agentic top-k is a per-search cap. Its repeated tool searches can expose more candidates than Standard RAG.

```powershell
& $Python -m experiments.prepare prepare --pdf-root $PdfRoot --manifest $Corpus --chunk-size 300 --chunk-overlap 50 --index
& $Python -m experiments.prepare prepare --pdf-root $PdfRoot --manifest $Corpus --chunk-size 500 --chunk-overlap 100 --index
& $Python -m experiments.prepare prepare --pdf-root $PdfRoot --manifest $Corpus --chunk-size 800 --chunk-overlap 120 --index
```

Each configuration receives a derived SQLite directory and a dedicated Qdrant collection. Collection metadata identifies the corpus fingerprint, chunk settings, cosine distance, and embedding signature. Live evaluation verifies the collection and current source fingerprints before running. The normal app cannot attach to an experiment collection without matching metadata. If a chunk exceeds MiniLM's token limit, preparation fails and the configuration is unavailable for live evaluation until it validates. Retrying the same preparation verifies and reuses compatible existing work. Keep the same Qdrant server for a prepared configuration.

## 4. Dry-run, budget, then run in Phase 7B

Use a private price file with numeric USD-per-million-token rates under `generation.input`, `generation.output`, and, for judging, `judge.input` and `judge.output`. Record current rates for the actual model choices. Set `$BudgetUsd` to the approved reservation budget. Select a conservative agent input estimate covering the complete multi-turn prompt, tool schemas, and accumulated tool history.

```powershell
$Options = @('experiments/private/approved.json','--corpus-manifest',$Corpus,
  '--chunk-size','500','--chunk-overlap','100','--top-k','5','--judge',
  '--prices','experiments/private/prices.json','--max-spend',"$BudgetUsd",
  '--max-questions','50','--max-requests','110','--max-judge-calls','500',
  '--concurrency','1','--output','experiments/runs/baseline-k5')
& $Python -m evaluation.runner @Options --dry-run
# Phase 7B only, after approvals, token-limit checks, and budget review:
# & $Python -m evaluation.runner @Options --live
```

Live generation and judging are separately opt-in. A fresh run refuses a reservation estimate over the configured maximum. The journal reserves target and judge costs before calls, counts interrupted attempts, and updates atomically. Progress prints question IDs and modes. Resume with the same options and `--live --resume`. Add `--retry-failed` to retry failed rows or judging, preserving prior rows in the checkpoint history. Raise the request or spend limit explicitly if a prior interruption exhausted its allowance. A crash after dispatch can lead to a repeated provider request on resume. The earlier reservation still counts. This is an estimate-based spend guard. Provider billing, hidden tokens, and underestimated multi-turn inputs can differ from reservations.

## 5. Report actual runs

```powershell
& $Python -m pip install -r backend/requirements-experiments.txt
& $Python -m experiments.report experiments/runs/baseline-k5/results.json --output experiments/reports/review --charts
```

Raw result JSON, CSV, and checkpoints are private and ignored by Git under `experiments/runs/`. Reports contain aggregate JSON, summary CSV, Markdown, and five PNG plots when the necessary metrics exist. Review aggregate outputs before publication. The reporter uses result files as input and skips charts with no data.

Retrieval relevance uses strict document/page overlap with a labeled span. Recall counts complete span coverage across the top-k union. Precision divides by k, and MRR summarizes reciprocal rank on the recorded ranking. Agent rows separate the initial successful search, deduplicated search results across calls, tool-delivered evidence, and final citations. Unanswerable questions have undefined retrieval metrics. Report their abstentions and failures separately. Failed requests and missing metrics remain visible through status counts, rates, and metric denominators.

Report means, medians, and interpolated latency p95. Paired differences use the same question IDs, with fixed-seed percentile bootstrap intervals only when at least ten complete pairs are available. Across runs, the report only pairs records with matching core settings and corpus, changing top-k or chunking while holding the other fixed. Intervals are exploratory. Fifty questions share documents, span different difficulty levels, and give limited precision for tail latency or subgroups. Report missing pairs, correlated evidence, model variability, and judge uncertainty. Avoid interpreting intervals as formal significance tests.

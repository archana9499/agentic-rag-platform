# Evaluation and observability

## Dataset

`evaluation/fixtures/dataset.json` contains four synthetic questions and two small synthetic PDFs. The annotations were checked against those PDFs and carry `fixture_verified` status. They are regression fixtures. The frozen 50-question benchmark is separate from these fixtures. See the [development report](development-experimental-report.md) for completed experiments and held-out status.

Use PDF byte SHA-256, 1-based physical page, and zero-based start-inclusive/end-exclusive character offsets into the trimmed, sorted extracted page text. Include the exact evidence text so validation can detect extraction drift. Include an expected answer and at least one positive span for answerable questions. Mark unanswerable questions explicitly and leave positive evidence empty. The schema also stores question ID, allowed document hashes, category, difficulty, and review status.

To build the benchmark:

1. Freeze the authorized corpus and preserve its exact PDF bytes. Ingest separate copies for each chunk configuration.
2. Draft 50 questions covering factual, multi-document, multi-page, long-document, confusing-passage, insufficient-evidence, agent-tool, and distractor categories. Include easy, medium, and hard records.
3. Have a human independently check each answer and all supporting spans against the source pages. Review each unanswerable question over its full scoped corpus. Mark the record `human_reviewed` only after this check.
4. Version the dataset, resolve document hashes and spans, and retain a review record. Keep fixtures separate. Changes to PDFs, extraction behavior, or labels require a new dataset version and revalidation.

## Metrics

| Deterministic metric | Definition |
| --- | --- |
| Precision@k | Number of the first k results overlapping a labeled evidence span, divided by k. |
| Recall@k | Fraction of labeled spans fully covered by the union of matching results among the first k. |
| Hit Rate@k | Per-question indicator of any hit among the first k. |
| MRR | Mean of the per-question reciprocal rank of the first overlapping result. A retrieved list with no match contributes zero. |

Span matching uses document hash, page, and offsets. For Agentic RAG, concatenate search result lists in tool execution order and keep the first occurrence of each source identifier. Page and chunk lookups inform the answer judge but do not enter the ranked retrieval metrics. Metrics are undefined on unanswerable questions. Failed requests are recorded separately. JSON summary means use defined values and include the denominator.

DeepEval judges faithfulness and answer relevancy, plus contextual precision, recall, and relevancy when supported. It receives the question, expected and produced answer, and excerpts supplied to the generator. Here judge metrics are marked not applicable when the question is unanswerable or the generator received no excerpts. Judge failure stays distinct from a legitimate zero. Models can misjudge grounding. Valid citation IDs establish source identity only. [DeepEval contextual relevancy](https://deepeval.com/docs/metrics-contextual-relevancy)

## Run locally

From the repository root in PowerShell:

```powershell
$env:PYTHONPATH = (Resolve-Path backend).Path
$env:APP_STORAGE_DIR = Join-Path $env:TEMP ('knowledge-eval-' + [guid]::NewGuid())
& backend/.venv/Scripts/python.exe -m evaluation.runner evaluation/fixtures/dataset.json --seed-fixtures
```

The command validates the synthetic PDFs and annotations without indexing, OpenAI calls, or judge calls. For a live run, use storage containing the indexed evaluation corpus and provision a backend OpenAI API key. OpenAI receives questions and excerpts when answering or judging. Use documents approved for that processing.

```powershell
& backend/.venv/Scripts/python.exe -m pip install -r backend/requirements-evaluation.txt
# Use an indexed corpus and a reviewed dataset before running.
& backend/.venv/Scripts/python.exe -m evaluation.runner path/to/dataset.json --live --judge --dataset-version reviewed-v1 --top-k 5 --threshold 0.25 --max-questions 5 --max-requests 10 --max-judge-calls 40 --concurrency 1 --prices path/to/prices.json --max-spend $BudgetUsd
```

`--live` enables both generation paths. `--judge` separately enables DeepEval with its telemetry disabled by the runner. `--model` and `--judge-model` select models supporting Responses structured output. `--seed` controls deterministic question ordering and selection, not model sampling. `--chunk-size` and `--chunk-overlap` assert the stored corpus configuration. `--standard-prompt-version` and `--agent-prompt-version` assert the versions implemented by the checkout. Use independent SQLite directories and Qdrant collections for different chunking configurations.

Request limits count paired application calls. Each agent call may use multiple model turns and retries, capped by server settings. Judge calls are independently capped across all questions, including attempts that fail. Judge input bytes, output tokens, and concurrency are also limited. These controls bound usage without guaranteeing a dollar budget. Generation usage is recorded where available. Provider billing can include additional input, retry, and reasoning tokens.

## Outputs and tracing

The runner writes `results.json` with dataset hashes, corpus and configuration, prompt hashes, SDK versions, summary counts, and complete per-question records. `results.csv` has one row per question and mode, with scalar metrics plus the original row as JSON. Missing scores stay null or blank. Keep exports private because they contain questions, excerpts, and answers. The default output directory is git-ignored.

Set `APP_LANGFUSE_ENABLED=true` plus backend-only `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and optionally `LANGFUSE_BASE_URL`. Use a Langfuse deployment compatible with Python SDK v4. Trace export is optional and best-effort. Successful API responses include `request_id` and a nullable `trace_id`. Nested spans have metadata-only operation names, timing, model and retrieval settings, and sanitized failure or retry status. The runner writes defined numeric scores against the trace ID with evaluation model, dataset version, and experiment ID. Generation content and tool arguments stay out of traces. [Langfuse tracing](https://langfuse.com/docs/observability/sdk/upgrade-path/python-v3-to-v4) · [Langfuse scoring](https://langfuse.com/docs/evaluation/evaluation-methods/scores-via-sdk)

The offline suite tests SDK interfaces with synthetic data, in-memory spans, and mocked model responses. Live judge behavior, cloud trace delivery, and benchmark outcomes require separate verification. The runner checkpoints attempts and completed rows. See [Phase 7A methodology](experiments.md) for the price file, resume controls, and reports. Provider model aliases can move. Use fixed model versions where available when comparing runs.

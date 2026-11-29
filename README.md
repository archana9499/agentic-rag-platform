# AI Knowledge Intelligence Platform

A local document intelligence application and an experimental comparison of **Standard and Agentic retrieval-augmented generation (RAG)**. Upload PDFs, index their text, search by meaning, and inspect answers with page-level citations. The development experiment is complete. The separately frozen held-out benchmark remains unexecuted.

[Development report and charts](docs/development-experimental-report.md) · [Technical architecture](docs/architecture.md) · [Dataset design](docs/benchmark-dataset.md)

## Architecture

```mermaid
flowchart LR
    UI["React · TypeScript · Vite"] --> API["FastAPI · Pydantic"]
    API --> PDF["PyMuPDF extraction"]
    PDF --> DB[("Local PDFs and SQLite provenance")]
    DB --> EMB["sentence-transformers · MiniLM"]
    EMB --> Q[("Qdrant")]
    API --> Q
    API --> LLM["OpenAI Responses API"]
```

```mermaid
flowchart TD
    Question["Question and authorized source scope"] --> Standard["Standard · retrieve ranked chunks"]
    Question --> Agent["Agentic · Agents SDK"]
    Agent <-->|"Search, read chunks, read pages"| MCP["Scoped in-process MCP tools"]
    Standard --> Guard["Shared benchmark egress policy and governed transport"]
    Agent --> Guard
    Guard --> Model["OpenAI · one Standard send or bounded Agentic loop"]
    Model --> Check["Validate evidence IDs and citations"]
    Check --> Result["Answer, explicit abstention, or execution error"]
```

SQLite retains document, physical page and character-offset provenance. Qdrant stores normalized MiniLM vectors. Both benchmark paths apply the same excerpt and metadata restrictions before provider calls. Optional Langfuse instrumentation and DeepEval checks were exercised separately on synthetic data.

## Development results

The frozen dataset contains **50 reviewed questions across 20 PDFs and 748 physical pages**. Development used 16 questions from seven PDFs. The paired baseline compared Standard and original Agentic RAG, followed by one Agentic-only corrective run on the same questions. All 48 scheduled evaluations produced records, including failures.

| Configuration | Answered | Abstained | Failed | Provider sends | Median latency | Reconciled cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Standard | 11 | 5 | 0 | 16 | 1.206 s | $0.0106584 |
| Agentic baseline | 6 | 0 | 10 | 72 | 5.430 s | $0.0844144 |
| Agentic amended | 9 | 1 | 6 | 61 | 5.206 s | $0.0707992 |

The amendment eliminated six turn-limit failures while retaining the provider-attempt cap. Six citation failures remained. On the five questions with applicable retrieval metrics in all three configurations, hit@5 was 60%, 80% and 80%, respectively. Final citation full-span coverage was 18%, 68% and 60% on that same subset. These are gold-evidence overlap measures. Answer correctness and claim-level citation faithfulness remain unmeasured. The saved human-rating inventory contains 16 execution-failure records and zero substantive ratings. Human review is closed. See the [report](docs/development-experimental-report.md) for denominators, transitions, usage, limitations and disclosure of earlier AI-assisted synthetic checks.

## Engineering highlights

- Validated PDF uploads, content-hash deduplication, physical page provenance and deterministic tokenizer-safe benchmark chunking.
- Evidence-scoped MCP tools with explicit abstention and separate execution-error reporting.
- Reproducible benchmark locks, split-isolated indexes, and local frozen gold annotations.
- Fail-closed benchmark egress, durable pre-send budget reservations, reconciled provider usage and zero automatic retries.
- Local Docker Compose workflow and GitHub Actions coverage for backend tests and frontend build.

## Aurora application

The Assistant supports tab-local follow-ups across Standard and Agentic RAG, with fresh evidence from the active document scope. Comparison remains standalone. The library separates read-only index verification from explicit Reindex, and Semantic Search defaults to a 0.25 cosine threshold. See the [Aurora release notes and restart instructions](docs/aurora-release.md).

## Public portfolio demo

The production image serves React and FastAPI on one origin with a private Qdrant service. The demo provides a shared synthetic library, isolated temporary uploads and durable AI usage admission. Live AI is disabled by default. See the [Railway deployment guide](docs/railway-deployment.md) and [release verification](docs/final-release-hardening.md).

The isolated localhost smoke test with `gpt-6-luna` passed on the synthetic garden sample. It verified Standard RAG, a model-rewritten follow-up that switched to Agentic RAG, successful MCP search and cited answers, and both lanes of standalone Comparison. All seven generation sends and seven exact-count requests completed with zero retries. The local ledger reconciled $0.000673448 against the $0.0260854 reservation cap. These results cover the live application smoke test. The historical development results above use their original benchmark configuration.

## Run locally on Windows

Install Docker Desktop with Linux containers. From the repository root in PowerShell:

```powershell
docker compose config --quiet
docker compose up --build -d
Invoke-RestMethod http://localhost:8000/health
Invoke-RestMethod http://localhost:6333/readyz
```

Open the [document library](http://localhost:5173) and [API docs](http://localhost:8000/docs). Upload a text-bearing PDF you are authorized to use, index it, then try semantic search. Compose persists PDF data, vectors and model cache across `docker compose down`. The first indexing run may fetch the embedding model if it is uncached.

Chat is optional and sends the question and selected excerpts to OpenAI. Set `OPENAI_API_KEY` privately in the ignored root `.env` for Compose or `backend/.env` for native execution. Copy the corresponding `.env.example` only when setting up a new file. Use authorized documents and keep secrets out of browser variables and Git. Compose is bound to loopback and intended for single-user development.

For native work, run the backend and frontend in separate PowerShell terminals. Start Compose's Qdrant service separately if using retrieval.

```powershell
# Backend terminal, from the repository root
docker compose up -d qdrant
Set-Location backend
py -3.11 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
& .\.venv\Scripts\python.exe -m pip install --index-url https://download.pytorch.org/whl/cpu torch
& .\.venv\Scripts\python.exe -m pip install -r requirements-retrieval.txt
& .\.venv\Scripts\python.exe -m uvicorn app.main:create_app --factory --reload
```

```powershell
# Frontend terminal, from the repository root, with Node.js 24
Set-Location frontend
npm.cmd ci
npm.cmd run dev
```

```powershell
# Local checks after installing dependencies
Push-Location backend
& .\.venv\Scripts\python.exe -m pytest
Pop-Location
npm.cmd --prefix frontend run build
```

Public evaluation fixtures are synthetic. Benchmark datasets, gold annotations, raw execution records, reviewer material and credentials stay local. The [historical evaluation guide](docs/evaluation.md) describes the fixture tooling.


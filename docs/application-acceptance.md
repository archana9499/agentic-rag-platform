# Local application acceptance checklist

Use an isolated Compose project and disposable PDFs. Start Docker Desktop in Linux-container mode. From the repository root in PowerShell:

```powershell
# Disable paid chat and external telemetry in these containers.
$env:OPENAI_API_KEY=''
$env:APP_LANGFUSE_ENABLED='false'
$env:LANGFUSE_PUBLIC_KEY=''
$env:LANGFUSE_SECRET_KEY=''
docker compose --env-file .env.example -p knowledge-manual config --quiet
docker compose --env-file .env.example -p knowledge-manual build --no-cache
docker compose --env-file .env.example -p knowledge-manual up -d --no-build
docker compose --env-file .env.example -p knowledge-manual ps
Invoke-RestMethod http://localhost:8000/health
Invoke-RestMethod http://localhost:6333/readyz
```

Open [the app](http://localhost:5173) and [API docs](http://localhost:8000/docs). Change the published ports and matching API URL/CORS origin if these ports are occupied. The first image build may fetch dependencies, and the first indexing operation may fetch the pinned embedding model if it is uncached. Compose uses separate named document, model and vector volumes for this project. Stop with `docker compose --env-file .env.example -p knowledge-manual down` and keep the volumes for the restart check.

| Feature | Input or action | Expected |
| --- | --- | --- |
| Startup, health and API connection | Open the UI and API docs. Check health, Qdrant readiness and an empty document list. | Healthy API, ready Qdrant, rendered UI and empty-library message. |
| PDF ingestion and metadata | Upload `evaluation/fixtures/garden.pdf` and `archive.pdf`. Refresh. Use `GET /documents/{document_id}` in API docs. | Garden has two pages and archive has one. Page/chunk totals persist. Detail identifies the source page and chunk offsets. |
| Duplicate and invalid uploads | Upload the same bytes under a different name, a text file renamed to `not-a-pdf.pdf`, a broken PDF header, an encrypted PDF and a file above the configured limit. | Duplicate 409, non-PDF 415, malformed or encrypted PDF 422 and oversized file 413. No extra document rows. |
| Textless and long PDFs | Upload a scanned PDF with no text layer, a mixed-text PDF and a text-bearing PDF over 200 pages that fits the upload limit. | Textless pages are identified by physical page number, no OCR, a fully textless PDF has no chunks to index, and long PDFs preserve page counts and provenance. |
| Index lifecycle | Index each fixture, then use **Check index** and reload. | Pending changes to indexed. Check index reports verified points and does not write vectors. Reindex is the explicit rebuild action. |
| Token-dense PDF regression | Make a PDF page containing many short punctuation tokens (for example, repeated exclamation marks separated by spaces). Upload it and select **Index PDF**. | Upload and indexing succeed. Dense chunks split into smaller page-local pieces. Search returns those pieces with exact source offsets. Checking the index again should leave the count unchanged. |
| Semantic search and filters | Search `raised beds` globally, then filter to each fixture. Via API, try `top_k: 1` and an empty query. | Garden returns a ranked passage on page 1; an archive-scoped result never cites garden. Results show relevance and page provenance. Top-k caps results and an empty query is rejected. |
| Dependency errors and recovery | In the isolated stack only, stop Qdrant, try search or indexing, restart it, then retry. Stop the API and refresh the UI, then restart it. | Dependency errors are visible, uploaded metadata survives, and operations recover once the dependency is healthy. |
| Persistence and deletion | Stop and start the stack without deleting volumes; repeat search. Cancel a deletion, then confirm it. | PDFs and vectors survive restart. Cancel keeps the row. Confirm removes file metadata and indexed hits; detail returns 404. |
| Chat without credentials | With indexed fixtures, ask the question below in Standard, Agentic and **Compare both**. | Configuration error is shown for each path. No provider request is made. |
| Standard chat · paid, separate approval | Ask `How many raised beds does the trial garden have?` scoped to garden. Expand the citation. | Twelve beds with a citation pointing to garden page 1 and a supporting excerpt. |
| Agentic and compare · paid, separate approval | Repeat the same question in Agentic and **Compare both**. Ask `Who built the raised beds?` scoped to garden. | See each mode's answer and timing, and the Agentic tool summary. The unsupported question should abstain. Retrieval or tool errors are shown as errors. |
| Hosted observability · separate approval | Optionally validate with the existing [synthetic Langfuse smoke guide](observability-smoke.md). | Expected metadata, span parentage and smoke score delivery, with credentials and corpus text absent. This acceptance pass leaves telemetry off. |

For chat approval, configure the key privately in the Compose environment and recreate the backend. Keep Langfuse disabled unless cloud delivery is explicitly in scope. Never paste the key into the browser or a test report.

## Application indexing and benchmark reproduction

Application upload retains configurable page-local character windows (default 1,000 characters with 150 overlap). On indexing, the application checks the encoder's actual token limit (256 for the pinned MiniLM revision), including special tokens. It recursively bisects only overlength spans, coalesces identical offsets on affected pages, and saves the revised chunks to SQLite before creating vectors. Whitespace spans remain in SQLite for page reconstruction and are excluded from embedding. Rechecking an existing healthy index reuses its points. Previously failed application PDFs can be retried without another upload.

The historical benchmark retains its frozen 500/100-character policy, adaptive chunk identities and provenance, inventories, and split index configuration. Application coordinates and chunk counts can differ from benchmark coordinates and counts. The application indexing change does not migrate benchmark stores.


The frozen lock fingerprints shared backend source code. These application fixes change that fingerprint. A future benchmark execution would need the historically locked source or a separately approved lock. The historical lock was preserved.

## Release checks verified

- Fresh Docker Compose build resolved all declared dependencies. The rebuilt container imported OpenAI 3.60.0 and the Agents SDK, and `pip check` passed. The earlier missing import came from a stale cached image.
- Backend health, Qdrant v1.17.0 readiness, frontend HTTP and API base URL, and browser-origin CORS preflight passed.
- A synthetic garden PDF and a token-dense PDF uploaded, indexed and returned searchable chunks with exact page-relative offsets. The dense fixture produced four vector points. Metadata and search survived recreation of the Compose containers with their volumes retained. Deletion removed the document and its search results.
- All 141 automated tests passed with the two local Qdrant checks enabled. TypeScript and the Vite production build passed. The release check reused the pinned model cache offline with provider credentials and remote tracing disabled.
- Example credentials are blank. A pattern scan of public-facing sources found no credential matches. This workspace has no Git metadata, so tracking and history could not be verified. Revoke or rotate the previously exposed example credential if it is still active.

For the final Aurora enhancements and the existing-stack restart commands, see [Aurora release](aurora-release.md).

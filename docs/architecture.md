# Architecture

The [README diagrams](../README.md#architecture) summarize the application and governed benchmark paths. The [development report](development-experimental-report.md) records the executed configuration and results.

## Implemented in Phases 1–6

```mermaid
flowchart LR
    Browser["Browser / React document library"] -->|"Health and document API"| API["FastAPI"]
    Settings["Environment / Pydantic settings"] --> API
    subgraph Compose["Local Docker Compose services"]
        Vite["Vite dev server"]
        API
        API --> PDF["PDF validation and PyMuPDF extraction"]
        PDF --> Chunks["Page-local character chunking"]
        Chunks --> Data[("Document volume: SQLite and PDF files")]
        API --> Retrieval["Indexing and semantic search"]
        API --> Chat["Chat orchestration"]
        API --> Agent["Agents SDK Runner"]
        Agent --> MCP["Private MCP server"]
        MCP --> Retrieval
        MCP --> Data
        Agent --> LLM
        Chat --> Retrieval
        Chat --> LLM["OpenAI Responses API"]
        Data --> Retrieval
        Retrieval --> Model["Lazy-loaded MiniLM on CPU by default"]
        Retrieval --> Qdrant
        Qdrant["Qdrant"]
        Qdrant --> Storage[("Named volume")]
    end
    Vite -->|"Serves frontend assets"| Browser
```

- `backend/app/main.py` assembles the application and middleware. The factory accepts settings for isolated tests. `backend/app/core/config.py` reads `APP_CORS_ORIGINS` from the backend environment, with the backend `.env` as a fallback. `backend/app/api/health.py` defines the route and its Pydantic response contract.
- `GET /health` checks API liveness. It returns HTTP 200 and `{"status":"ok"}` without any external dependency. The pytest suite checks the response and preflight behavior for allowed and disallowed origins.
- `frontend/src/api/health.ts` owns the API base URL and validates the JSON contract at runtime. The app shell displays availability and supports retry. The request runs in the browser, so the API URL uses the host-published port in Compose.
- Compose binds published ports to loopback and persists Qdrant vectors, document data, and the downloaded model in separate volumes. [Qdrant local setup](https://qdrant.tech/documentation/quickstart/)
- GitHub Actions keeps the backend tests and frontend build in independent jobs. The frontend lockfile is used by CI and Docker.

## Ingestion and provenance

1. The API accepts a multipart `UploadFile`. The document router caps the total request body with 64 KiB of allowance for multipart framing. The service enforces the exact file limit while staging and hashing the bytes.
2. The service checks the PDF header and SHA-256 hash. PyMuPDF validates readability and extracts text in sorted order, page by page. Work is serialized on one dedicated extraction thread per process. Each original page keeps its 1-based physical position, including pages with no extractable text. [PyMuPDF page extraction and threading documentation](https://pymupdf.readthedocs.io/en/latest/faq/index.html)
3. The chunker trims surrounding whitespace from each page's extracted text and slices it into windows of at most `APP_CHUNK_SIZE` Unicode code points. Each next window starts `size - overlap` characters later. It stops when the end of the page is covered, so there is no trailing overlap-only chunk. Blank pages produce no chunks.
4. SQLite serializes document writes, enforces a unique hash, and commits metadata and chunks together. The original file moves from a staging name to `uploads/<uuid>.pdf` as part of the write workflow. The filename supplied by the client is display metadata. Deletion cascades to chunks and stages the PDF for removal, restoring it if the database operation fails.

| Storage | Fields |
| --- | --- |
| `documents` | UUID, display filename, SHA-256, byte size, page and chunk counts, JSON array of textless page numbers, chunk settings, and UTC creation timestamp |
| `chunks` | Document UUID, 1-based page number, 0-based index within the page, start-inclusive and end-exclusive character offsets into the trimmed page text, and chunk text |
| `uploads/` | Original PDF bytes under a server-generated filename, linked by document UUID |

The detail endpoint returns the document UUID and filename with each chunk, ordered by page and chunk index. Original page numbers refer to physical positions in the PDF. Printed page labels can differ.

## Indexing and retrieval

- `retrieval/embeddings.py` lazily loads the model once in the application's process and batches normalized float32 embeddings. Queries use the same encoder and normalization. The default MiniLM revision produces 384-dimensional vectors. [Pinned model revision](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/c9745ed1d9f207416be6d2e6f8de32d1f16199bf)
- `retrieval/vectors.py` creates or validates an unnamed cosine vector in Qdrant. Collection metadata records the model, revision, normalization, dimension, and encoder identifier. A missing or incompatible metadata signature on an existing collection produces a conflict. Each point uses UUIDv5 under the document UUID, keyed by page and chunk index. The payload includes chunk text, document hash, and page provenance. [Qdrant collection metadata](https://api.qdrant.tech/api-reference/collections/create-collection)
- SQLite adds a `document_index` table through the existing startup initialization. It stores document ID, state, error, index target fingerprint, and indexed chunk count. Rows absent from this table are pending. Writes advance through indexing to indexed after Qdrant acknowledges all batches. A partial write stays hidden from search. Retry clears the partial vector set and rebuilds it. An interrupted indexing state becomes failed at process startup.
- Deletion hides the document from retrieval before vector cleanup and removes SQLite records and the original file after Qdrant confirms cleanup. If cleanup cannot be confirmed, the document and its chunks remain available for retry.
- Search restricts candidates to SQLite documents marked indexed for the active target, applies optional document IDs and a cosine threshold in Qdrant, then reads the selected source text and provenance from SQLite. The request returns ranked chunks only.

The search response records effective top-k, filters, threshold, collection, model signature, and elapsed milliseconds. Each hit includes the chunk size and overlap used during ingestion. For future comparisons, hold the corpus and query/relevance labels fixed, use separate data directories and collections for each chunk configuration, and retain run configuration with scored hits. The elapsed time includes query encoding and can include a cold model load.

Before embedding, the service tokenizes without truncation, counts special tokens, and rejects inputs above the model's effective sequence limit. Application indexing bisects overlength spans before embedding and preserves their page offsets. Read-only verification checks every expected point ID and canonical payload against SQLite, then checks cardinality for extra points. Explicit Reindex rebuilds stored application chunks. The fingerprint covers text, offsets, document hash, chunk settings, model signature, and token-check policy. Search checks the matched payload and fingerprint against SQLite before returning it. Legacy points require reindexing. Verification checks identity and source content and cannot detect vector corruption that leaves the expected payload intact.

## Retrieval-augmented generation

1. `api/chat.py` validates the question and reuses the semantic-search filters and their ranges. `chat/service.py` calls the same retrieval service with chat-specific defaults, so queries use the same embedding model and Qdrant safeguards.
2. The orchestrator considers candidates in rank order and includes whole, nonempty excerpts that fit the budget. It counts UTF-8 bytes of the question and evidence JSON, system instructions, and response schema, with an allowance for protocol framing. This conservatively budgets byte-level tokenization and can admit fewer excerpts than a model-specific tokenizer. No request is sent if no excerpt fits.
3. `chat/prompts.py` defines the versioned instructions and schema. The SDK sends instructions separately from a JSON input containing the question and numbered excerpts. Evidence remains untrusted. The request enables Structured Outputs, disables automatic input truncation and response storage, and supplies no tools or conversation history. The service retries only transient failures with bounded exponential backoff. Application logs record failure codes and attempts without logging prompts or provider error bodies. [OpenAI Responses API](https://developers.openai.com/api/reference/resources/responses/methods/create)
4. The response validator rejects malformed output, answers without citations, and numerical citation markers outside the selected evidence set. Citation excerpts, page numbers, and offsets come from SQLite-backed retrieval metadata. An explicit model abstention is replaced with a consistent insufficient-evidence message. The UI renders all model text as plain text.

The API response records the prompt version, requested and returned model, temperature, output limit, input budget, retrieval configuration, and retrieval and generation milliseconds. Retain these with the question, source excerpts, document hashes and chunk settings for future DeepEval datasets. Generation timing includes retries and backoff. The browser retains a transcript in memory, while the backend processes each turn independently.

## Agentic retrieval

- One OpenAI Agents SDK Runner handles each request. `agentic/service.py` sets the versioned instructions, structured output, and turn and deadline limits. It uses the backend's OpenAI credentials with bounded retries for transient provider failures. Tracing is disabled, and the model's response storage is disabled.
- `agentic/tools.py` builds a per-run FastMCP server using the official Python MCP SDK. The Agents SDK discovers and calls its four read-only tools over Streamable HTTP. HTTPX delivers those requests directly to the ASGI app, so no MCP port is bound or exposed. Each connection and session manager is closed on exit.
- The server checks the fixed request scope before reading documents or accepting a search filter. Search delegates to the existing retrieval service. SQLite provides exact chunks and document summaries. The page tool reconstructs bounded prefixes from stored chunks using character offsets to remove overlap. Textless pages return an empty excerpt.
- The MCP client validates structured output and source offsets before returning tool results to the model. It assigns numbered citation IDs only to usable excerpts actually returned during that run. The existing citation validator checks the final answer against this ledger. Tools never expose raw file paths, write access, or commands.
- Failed calls produce sanitized tool errors and the agent can recover with another permitted tool. If no usable evidence remains after a tool failure, the request fails explicitly. The response reports ordered tool names, outcomes, durations, search retrieval time, summed model time including retries, total server time, prompt version, effective settings, and requested model. It contains no tool arguments or provider errors.

## Current limitations

Extraction uses the text layer, so scanned pages without one are reported as textless. Fixed character windows may split words, and complex layouts can extract in an unexpected order. Ingestion is synchronous from the caller's perspective and holds the bounded PDF bytes and generated chunks in memory during processing. A process or machine crash between filesystem and SQLite operations can leave staged or orphaned files. The local storage workflow has no crash reconciliation worker.

Indexing is synchronous and assumes one backend process per SQLite database. Indexing and deletion share a process-local lock, and competing mutations can return HTTP 409. Search uses the indexed document IDs as a Qdrant filter, which is intended for a local corpus. Stale hits are filtered after ranking and can reduce the number of returned results. In-place migration between Qdrant targets or model signatures is out of scope. Use a separate data directory and collection for a different model or restore the original settings before modifying existing indexed documents.

Prompt separation, tool-free generation, and citation validation reduce the impact of prompt injection. A model can still misinterpret an excerpt, cite it for an unsupported claim, or repeat unwanted content from it. Citation validity is a structural check. Chat does not yet verify entailment or resolve follow-up questions through history.

The agent treats tool output as untrusted data. Tool scoping and citation validation are enforced in code. It shares the local application's single-user trust model. It has no user authentication, and request scope is a filter over the local library. Native retrieval work already running in a thread can finish after an agent tool times out, but its output cannot enter the citation ledger. The evidence byte budget caps unique excerpts, while the tool and turn caps bound repeated excerpts and metadata. The agent reports the configured model ID, which may be an alias.

## Evaluation and observability

Both chat modes share a request execution wrapper. It creates a correlation ID and, when enabled, a Langfuse root span. A private OpenTelemetry provider and metadata-only child spans cover retrieval, context assembly, OpenAI, agent execution, and MCP. Agents SDK trace export stays disabled. The evaluation runner calls the same execution wrapper and attaches defined scores to the corresponding trace. Vendor instrumentation is isolated from chat failure handling.

The runner resolves dataset hashes to the current SQLite documents and checks exact source spans before execution. It evaluates paired requests with the same scope and retrieval settings, stores raw per-question records and configuration, and keeps deterministic retrieval metrics separate from DeepEval judge scores. Standard RAG exposes its ranked evidence and selected context. Agentic RAG exposes ranked search candidates separately from the successful evidence returned to the agent. See [evaluation protocol](evaluation.md) for the ranking contract and current limitations.

## Planned boundaries

| Area | Planned responsibility |
| --- | --- |
| Evaluation and experiments | Build a 50-question DeepEval suite and measure retrieval quality and latency across configurations. |
| Observability and deployment | Add Langfuse traces and prepare a Render deployment when runtime and data requirements are established. |

## Aurora conversation and source presentation

Application uploads use layout-aware extraction for ordinary two-column pages. Existing text and frozen corpora retain their original extraction. Aurora resolves source links using page, chunk and code-point coordinates. Search has its own configurable cosine floor (default 0.25). The Assistant serializes bounded tab-local history for standalone query rewriting, then runs fresh scoped retrieval through the selected mode. Comparison bypasses that history. See [retention, scope, and deployment limits](aurora-release.md).

## Public portfolio deployment

The production image serves React on the FastAPI origin and connects to private Qdrant. The demo uses a separate SQLite directory and vector collection, owner-scoped document operations, one-hour anonymous workspaces, protected synthetic samples and durable workflow reservations. Live AI starts paused. See the [Railway diagram, volumes, and configuration](railway-deployment.md).

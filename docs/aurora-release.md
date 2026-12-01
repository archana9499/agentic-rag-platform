# Aurora application enhancement

This release applies to the local application. The historical experiment report, datasets, locked configurations, index targets, approval records, and recorded costs remain separate.

| Feedback | Application change |
| --- | --- |
| F01 | **Check index** is read-only and reports point count and provenance consistency. **Reindex** explicitly regenerates points. |
| F02 | Search excerpts, citations and source details render readable text with raw text available when formatting differs. SQLite text and code-point offsets are the source of truth. |
| F03 | Source actions resolve a document, physical page and chunk to the matching pagination window. The selected excerpt is expanded and highlighted. Page-only citations open their page range. |
| F04 | Semantic Search defaults to a configurable 0.25 cosine threshold. Results may contain fewer than top-k hits. |
| F05–F06 | Answers render a safe Markdown subset without HTML injection. Numeric markers link to the unchanged evidence IDs, and citation cards sort numerically. |
| F07 | Newly uploaded application PDFs use gutter detection for ordinary two-column pages and fall back to the original reading order for other layouts. |
| F08 | Both application modes require structured claims with evidence IDs and supporting quotes. The backend verifies the quoted source units and renders their inline citations. |
| F09 | Estimated cost uses recorded usage, reported cached input, and a supported model price. Missing usage, retry ambiguity or an unsupported price leaves cost unavailable. |
| F10 | Agent insight rows show ordered tool events, durations, statuses, returned evidence counts and top-k where reported. |
| F11–F12 | Assistant shares one bounded tab-local conversation across both modes. The request captures its mode and document scope. Historical messages resolve references. Fresh retrieval and scoped tools determine evidence. |
| F13 | Chronological messages, an independently scrollable transcript, bottom composer, latest-message control, and New Chat and Clear Chat. |
| F14 | A shared comparison table and compact bars show performance above independently resolved results. Percentage differences require a positive Standard baseline and successful execution from both modes. |
| F15 | Historical methodology, subset denominators, metric definitions, usage and scope charts, engineering trade-offs, and a public aggregate report. |

## Architecture and retention

The Assistant keeps up to 40 displayed turns in React memory. The next question may send at most four prior answered or clarification turns, each with bounded text. Refresh, tab close, New Chat and Clear Chat discard this state. Navigation within the same tab retains it. The API stores no conversation transcripts, and a conversation ID is a correlation value. Every request that includes history can incur one additional OpenAI rewrite call. The original question remains visible. Ambiguous references yield a clarification response without running answer generation. The comparison and search workspaces send no history.

Prior answers are untrusted reference context for the rewrite. The rewriter cannot select documents. Standard retrieval and Agentic MCP use the request's explicit document IDs, and the application refuses out-of-scope evidence. An unavailable selected document requires a deliberate scope change in the UI. Historical citation links to deleted documents show the source error. The live preview uses non-streaming responses. There is no cancellation of model-side work.

Application grounding verifies each supporting quote against the excerpt actually offered to the provider and uses the original source coordinates for its citation. Claims with invalid quotes or citations are discarded independently. Validated excerpts from multiple passages may be combined in a partial answer. When draft wording differs from the quotes, the application displays the verified source text and labels the answer partial. No available component independently verifies semantic entailment within the current call limits. MiniLM similarity ranks retrieval candidates. A verified quote establishes what the source says, while its relevance and completeness still depend on retrieval and quote selection.

The price table covers GPT-4.1 mini and its dated snapshot, using [published OpenAI text token pricing](https://developers.openai.com/api/docs/models/gpt-4.1-mini). Usage combines rewrite and answer calls where reported, including Agentic continuations. Estimates cover supported usage at standard rates and are separate from historical reconciled costs.

## Existing documents and experimental reproduction

Layout extraction affects future uploads. Existing records retain their original text, offsets and index. Explicit Reindex rebuilds vectors for the stored text. It does not re-extract PDFs. A document that needs the new reading order must be uploaded under the new policy after its old record is deliberately removed. Complex tables, unusual gutters and scanned pages still need review. The benchmark configuration and its original extraction path were preserved. Its code lock fingerprints shared source, so historical reproduction needs the historically locked source or new approval for a new lock.

## Local restart

Run the following from the repository root in PowerShell for the existing local Compose project. It assumes the existing isolated model-cache staging directory and offline override from local verification. Restart keeps the backend container's existing private settings. Qdrant and the data volumes are reused.

```powershell
$env:BACKEND_PORT='28000'
$env:FRONTEND_PORT='25173'
$env:QDRANT_PORT='26333'
$env:VITE_API_BASE_URL='http://localhost:28000'
$env:APP_CORS_ORIGINS='["http://localhost:25173","http://127.0.0.1:25173"]'
$env:RELEASE_MODEL_STAGING=Join-Path ([System.IO.Path]::GetTempPath()) 'knowledge-release-model-c9745ed'
$offline=Join-Path ([System.IO.Path]::GetTempPath()) 'knowledge-release-offline.compose.yaml'
$opts=@('--env-file','.env.example','-f','compose.yaml','-f',$offline,'-p','knowledge-release')
docker compose @opts build frontend
docker compose @opts up -d --no-deps --no-build --pull never frontend
docker compose -p knowledge-release restart backend
Invoke-RestMethod http://localhost:28000/health
Invoke-RestMethod http://localhost:26333/readyz
```

Open [Aurora](http://localhost:25173). A fresh checkout can use the [clean Compose launch](application-acceptance.md). If you recreate the backend instead of restarting it, supply credentials through private configuration. Do not print the rendered Compose environment.

## Public deployment review

Compose binds to loopback. The library and conversation flow assume one trusted local user. Document filtering is retrieval scope, and the application has no authenticated tenant ownership or per-user usage controls. Public exposure requires authentication and per-document authorization, abuse and spend controls, upload-processing isolation, and managed secret and network configuration. Current request-size limits, PDF validation, disabled provider-side response storage, and scoped evidence do not provide a public tenancy boundary. OpenAI lists the configured model as deprecated. Verify availability and pricing before public release.


## Files and verification

- Backend API: `app/api/documents.py`, `search.py`, `chat.py`, and `agent.py`. Storage and indexing changes are in `app/documents` and `app/retrieval/service.py`. Application chat orchestration, prompt guidance and usage accounting are in `app/chat` and `app/agentic`.
- Frontend: `Documents.tsx`, `SearchPanel.tsx`, `ChatPanel.tsx`, `Passage.tsx`, `Evaluation.tsx`, `App.tsx`, `Overview.tsx`, typed API clients, styles and public report assets. Compose and example settings declare the application search threshold.
- Local running stack: verified upload, duplicate and invalid rejection, repeated read-only verification, threshold filtering, exact page-12 source selection, and two-column text and paragraph order. A disposable document and its vectors were deleted. Existing document and vector counts and the collection inventory were unchanged.
- Isolated browser mock: verified safe Markdown, unchanged citation IDs sorted numerically, exact source opening, Standard-to-Agentic follow-up with a new scope, comparison independence and partial failure, New Chat, Clear Chat, refresh reset, mobile layout, light and dark themes, and evaluation denominators.
- The public report and figures served by Aurora match the existing aggregate files. Example credentials are blank. Git tracking could not be checked because this workspace has no Git metadata.
- Live OpenAI answer quality and live usage capture were outside this pass. Verification used deterministic fixtures, local embeddings and mocked provider responses. No paid provider requests, model downloads, benchmark runs or deployment occurred.

Automated verification on the final source: **146 backend tests passed**, including both live-local Qdrant tests. Pytest reported 11 existing MCP client deprecation warnings. **4 frontend tests passed**, and TypeScript compilation, the Vite production build and the Compose frontend rebuild passed.

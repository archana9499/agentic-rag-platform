# Final Aurora release hardening

This is an application release. Historical development metrics describe the recorded runs and do not measure this release. The frozen datasets, benchmark locks, records, source studies and public report were preserved.

## Feedback resolution

| Area | Status and result |
| --- | --- |
| Index verification and document lifecycle | Existing read-only check preserved and expanded to report healthy, missing, incomplete, inconsistent or unindexed state. Explicit Reindex is separate. Existing PDF validation, duplicate handling, interrupted-index state and deletion retained. |
| Extraction, readability and source navigation | Existing column-aware extraction, readable presentation, raw text, exact page/chunk navigation and Unicode offsets retained. Existing documents need no migration. |
| Semantic search | Existing server scope, configurable 0.25 threshold, scores and empty states retained. |
| Grounding and citation presentation | Existing citation numbering and safe Markdown retained. Both application routes now require claim-level citation structure, reject supplemental claims around admitted evidence gaps, and check that partial answers quote cited evidence. Full-answer factual entailment still depends on model adherence. |
| Conversation and reset | Existing tab-local state retained. Independent questions bypass rewriting, unresolved references ask for clarification, and New chat clears context with confirmation when necessary. Documents remain available. |
| Personal questions and starter prompts | Common personal-memory requests return a local scope explanation. General unrelated requests may still abstain after retrieval. Starter buttons were removed. Genuine execution failures remain separate. |
| Insights and comparison | Estimated costs and scoped evidence retained. Rewrite latency is separate from answer-generation latency. Demo comparisons sequence the two independently admitted requests. |
| Evaluation and technical report | Historical results and methodology retained. New in-app safe report view renders tables and charts with a return link and Markdown download. |
| Public demo | Anonymous ownership, read-only samples, capped temporary uploads, expiry/cleanup and durable daily admission implemented. The initial public release keeps live AI paused. Live provider/model availability and Railway behavior remain unverified. |
| Production packaging | Single-origin Docker image and Railway instructions added. Actual deployment, spending approval and public live inference are pending owner decisions. |

## Design

- The application chat wrapper handles local intent checks, optional rewriting, and grounding while the historical runner continues to call its original execution entry point. Reference detection is heuristic and covers common follow-up grammar. No transcripts are stored by the API. Refresh, tab close and New chat end the browser's context.
- Demo ownership is a server-side SQLite relation. A secret cookie identifies workspace state, using a digest in the ledger. Shared IDs are included read-only. Active scope is passed to Standard retrieval and to the Agentic MCP tool ledger. Duplicate PDFs are checked per owner.
- One worker coordinates cleanup and local in-flight limits. SQLite serializes cost reservations durably; an unresolved reservation stops new starts for its UTC day. Search, documents and Evaluation work without a provider key. See the exact limits and conditions in the [Railway guide](railway-deployment.md).
- The root image uses an allowlisted build context and serves the React bundle on the FastAPI origin. Qdrant is private and persistent. The local development Compose topology is retained.

## Files

- Backend: `app/core/demo.py`, configuration and startup, chat orchestration and prompts, document and search routes, extraction and ownership storage, and retrieval verification.
- Frontend: Assistant reset and demo controls, document badges, navigation, report rendering, and styles.
- Packaging and docs: root Dockerfile and allowlist, production environment template, README, architecture notes and Railway deployment instructions.
- Regression tests: application grounding and reset, isolation and sample protection, persistent atomic admission, report rendering and existing research aggregates.

## Owner checklist

1. Review Git history from a real checkout and confirm the former exposed credential is revoked. This workspace has no Git metadata.
2. Approve a limited search-only Railway pilot and review the two-service setup and costs.
3. Keep live AI paused until a supported priced provider model, working live scopes and a suitable budget are verified under separate approval.


## Verification results

- Backend: **152 passed**, zero failed or skipped, with local Qdrant integration enabled. Pytest reported 11 existing MCP deprecation warnings.
- Frontend: **5 passed**, zero failed or skipped. TypeScript and Vite production build passed. The report renderer escapes literal HTML and allows only approved local assets.
- Built the root production Dockerfile and ran the image against a separate private Qdrant container. The running app served the same-origin bundle and report, seeded the synthetic sample using the pinned offline cache, and passed readiness, upload, duplicate, index, scoped search and deletion checks. Cross-session requests and writes to sample documents were denied. The browser rendered five report tables and both charts, opened exact search provenance, and passed a narrow dark-theme layout check.
- Restarted both production-check containers. The same anonymous session, sample ID and temporary upload remained available, with a healthy persisted vector. Deleted the disposable test document afterward. Idle memory immediately after the persistence check was approximately 423 MiB for Aurora and 147 MiB for Qdrant. This is a single snapshot, with no load or cold-start capacity claim.
- Scanned the served production JavaScript for credential patterns and verified that private routes and environment-file paths were unavailable. The report and chart bytes matched the original public assets. Git history could not be checked in this workspace.
- Existing manual acceptance results came from the owner. This round used deterministic tests, a local production container, and browser smoke checks. No paid provider calls, external telemetry, model downloads, benchmark runs, pushes or deployments occurred.

## Verdict

**READY FOR DEPLOYMENT WITH SPECIFIED CONDITIONS** for a limited search-only pilot, after the Git and credential checks and owner approval. Live AI remains disabled. Opening live AI requires model availability, approval of a workable budget and separate verification. A full-response citation is a provenance signal rather than proof of factual entailment.

# Development experiment report

Development experimentation and human review are closed. The paired baseline and one Agentic-only corrective run produced **48 evaluation records**. The amended agent completed **10 of 16** evaluations without execution failure, up from **6 of 16** in the original agent. Standard RAG completed **16 of 16**. These figures describe execution outcomes. Answer correctness and claim-level citation faithfulness remain unmeasured. The held-out benchmark was preserved and never executed.

## System and experimental design

The React, TypeScript and Vite client calls a Python 3.11+ FastAPI backend with Pydantic configuration. PyMuPDF extracts page text and SQLite stores metadata and source offsets. Local sentence-transformers MiniLM embeddings are normalized, 384-dimensional vectors searched in Qdrant. Standard RAG performs one retrieval and one OpenAI Responses call. Agentic RAG uses the OpenAI Agents SDK to orchestrate bounded in-process MCP searches, chunk fetches and page reads. Both paths validate returned citations against issued evidence identifiers and apply the same outbound source policy in the benchmark. Docker Compose supports local development and GitHub Actions runs tests and builds. See the [system diagrams](../README.md#architecture).

The authorized corpus was checked for edition, reuse rights, SHA-256 identity, page provenance and extraction quality. Layout-sensitive or unverified text was excluded from evidence selection. Human-reviewed questions cover direct retrieval, paraphrase, multi-chunk synthesis, multi-document reasoning and abstention. Gold evidence is anchored to document, physical page and character offsets. Document families stay within one split.

| Split | PDFs | Physical pages | Text-bearing pages | Indexed chunks | Frozen questions |
| --- | ---: | ---: | ---: | ---: | ---: |
| Development | 7 | 381 | 376 | 2,823 | 16 |
| Held-out | 13 | 367 | 363 | 3,254 | 34 |
| Total | 20 | 748 | 739 | 6,077 | 50 |

The primary protocol was split-corpus discovery, with both modes searching the same authorized development split. Known-document QA is a separate secondary protocol and is outside these results. The paired baseline used a balanced seeded order. The subsequent Agentic-only run reused the same 16 questions. The benchmark used page-local 500-character windows with 100-character overlap, plus a deterministic midpoint fallback when the pinned tokenizer exceeded 256 tokens including special tokens. Blank chunks were excluded. Both runs used top-k 5, a Qdrant cosine threshold of 0.25, and `gpt-4.1-mini` with observed snapshot `gpt-4.1-mini-2025-04-14`. Generation allowed 700 output tokens per send, with concurrency one and zero retries.

## Execution, latency and usage

![Execution outcomes and provider attempts by configuration](assets/development-execution.png)

| Metric | Standard | Agentic baseline | Agentic amended |
| --- | ---: | ---: | ---: |
| Scheduled / recorded | 16 / 16 | 16 / 16 | 16 / 16 |
| Answered / abstained / failed | 11 / 5 / 0 | 6 / 0 / 10 | 9 / 1 / 6 |
| Turn-limit / invalid-citation failures | 0 / 0 | 6 / 4 | 0 / 6 |
| Provider attempts | 16 | 72 | 61 |
| Tool calls / successful | 0 / 0 | 62 / 61 | 45 / 45 |
| Search / page / chunk calls | 0 / 0 / 0 | 19 / 39 / 4 | 17 / 26 / 2 |
| Mean / median / max latency (seconds) | 3.375 / 1.206 / 35.886 | 5.141 / 5.430 / 9.509 | 5.846 / 5.206 / 14.712 |
| Input / output tokens | 22,546 / 1,025 | 195,972 / 3,766 | 161,682 / 3,829 |
| Reconciled cost (USD) | $0.0106584 | $0.0844144 | $0.0707992 |

Latency includes all scheduled items, including failures. All 149 provider attempts reconciled. Development cost was **$0.1658720** and the tracked total including the later governed synthetic smoke executions was **$0.1660984**. The amended agent made 11 fewer sends and 17 fewer tool calls. Its median decreased while its mean and maximum increased. An answered or abstained status is a runtime outcome. Validating the abstention itself would require substantive scoring.

### Question-level transitions and failure analysis

| Original outcome | Amended outcome | Questions |
| --- | --- | ---: |
| Answered | Answered | 5 |
| Answered | Abstained | 1 |
| Turn limit | Answered | 4 |
| Turn limit | Invalid citation | 2 |
| Invalid citation | Invalid citation | 4 |

All six original turn-limit cases requested a tool on the sixth provider turn, which required a seventh send to finalize. Those cases made 28 page reads and eight searches, with repeated or overlapping reads. Three produced no citable evidence. The amendment retained the six-send cap, saved the sixth send for finalization with tools disabled, and clarified when to search, read pages and reuse numeric citation identifiers. Citation validation stayed strict. The recorded identifier mappings showed no collision. The original rejected output text is unavailable, so unsupported model references, formatting or extraction problems cannot be distinguished for the four recurring citation failures. The two newly surfaced citation failures followed prior turn-limit failures.

## Retrieval and citation coverage

First-search hit@5 and MRR measure ranked retrieval. Document, page and full-span citation coverage compare issued citations to gold evidence coordinates. Span coverage and overlap describe evidence availability. Different numbers of successful answerable rows contribute to each configuration’s mean.

| Metric | Standard (n=14) | Agentic baseline (n=5) | Agentic amended (n=9) |
| --- | ---: | ---: | ---: |
| First-search hit@5 | 64.3% | 80.0% | 55.6% |
| First-search MRR | 0.458 | 0.480 | 0.383 |
| First-search full-span coverage | 35.0% | 28.0% | 21.1% |
| First-search overlap fraction | 15.7% | 16.0% | 11.1% |
| Final citation document coverage | 67.9% | 90.0% | 94.4% |
| Final citation page coverage | 64.3% | 80.0% | 55.6% |
| Final citation full-span coverage | 35.0% | 68.0% | 44.4% |

![Retrieval and citation coverage for the five questions with metrics in all three configurations](assets/development-matched-coverage.png)

| Matched metric (same 5 questions) | Standard | Agentic baseline | Agentic amended |
| --- | ---: | ---: | ---: |
| First-search hit@5 | 60% | 80% | 80% |
| First-search MRR | 0.467 | 0.480 | 0.490 |
| First-search full-span coverage | 18% | 28% | 28% |
| First-search overlap fraction | 16% | 16% | 16% |
| Final citation document coverage | 70% | 90% | 90% |
| Final citation page coverage | 70% | 80% | 80% |
| Final citation full-span coverage | 18% | 68% | 60% |

On the separate nine-question Standard/amended intersection, first-search full-span coverage was 21.1% for both. Final citation full-span coverage was 21.1% for Standard and 44.4% for amended Agentic. Matching controls for question membership but selects for completed, applicable cases. None of these values establishes answer correctness, claim support or citation faithfulness.

## Human-review closeout and AI assistance

The saved randomized, blinded packet contains 48 items. The append-only rating inventory contains **16 execution-failure records with null correctness** and **zero scored substantive responses**. All 32 substantive items, comprising 26 answers and six abstentions, remain unscored. Human evaluation of responses is incomplete and closed. Question and evidence review before the experiment was separate. In an earlier synthetic smoke test, DeepEval used an AI judge for one Standard answer and recorded 1.0 each for faithfulness and answer relevancy. That check is separate from this benchmark. Codex assisted with aggregating recorded metrics and preparing this documentation. No AI or human scores were added to the development ratings.

## Security and reproducibility

- PDF size and parser checks, safe storage paths and SHA-256 duplicate detection protect the local ingestion path. The app is intended for local single-user development.
- Dataset, index, code and configuration fingerprints support repeatability. The network-enabled development launcher verifies a content-free attestation for the combined split integrity check and verifies its authorized development inputs independently.
- The governed transport checks authorization and exact configuration before dispatch, restricts the provider endpoint, and records a durable reservation and attempt before each send. It halts on insufficient funds or uncertain usage. The conditional reservation and provider spending control carry residual billing uncertainty.
- The same fail-closed external-processing policy covers initial retrieved excerpts, tool results including entire-page reads, and outbound publication metadata. Gold annotations, raw run records, corpus files and reviewer material stay local. No paid judges or external telemetry were used in the development runs. Optional Langfuse and DeepEval checks were separate smoke tests.
- This public report contains aggregate results. Public synthetic fixtures support offline tests without access to private benchmark assets.

## Limitations and future work

The corpus is curated, PDF extraction is imperfect, and small development subsets limit generalization. Development reuse selects the amended configuration for improved runtime reliability and lower usage, while citation failures remain unresolved. An independently authorized future study could retain permitted rejected outputs for diagnosis, complete blinded answer assessment under the rubric, and test generalization on the separately preserved held-out split after its source-processing permissions are cleared. No deployment or held-out performance is claimed.


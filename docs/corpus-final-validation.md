# Phase 7B.5 final corpus validation

Validated 23 November 2026. All three approved primaries passed for local evaluation of agency-authored text. No reserves were acquired and no new candidates were skipped or rejected. All 17 prior accepted PDF hashes and all 17 prior exclusion decisions were preserved.

| Split | Accepted PDFs | Physical pages | Text-bearing pages | Chunks |
| --- | ---: | ---: | ---: | ---: |
| Development | 7 | 381 | 376 | 2,812 |
| Held-out | 13 | 367 | 363 | 3,100 |
| **Total** | **20** | **748** | **739** | **5,912** |

## New acquisitions and attribution

| Publisher and exact edition | Split | Physical / text pages | Chunks | Reuse decision |
| --- | --- | ---: | ---: | --- |
| [Evaluation Task Force Strategy 2026–2029](https://www.gov.uk/government/publications/evaluation-task-force-strategy-2026-2029), UK Cabinet Office / Evaluation Task Force | Development | 20 / 20 | 140 | GOV.UK OGL v3 default covers official text. No overriding PDF notice or separate third-party asset credit was identified. Credit the Cabinet Office and Evaluation Task Force, include the OGL v3 attribution and link, and exclude branding. Physical p.2 discusses the earlier 2022–2025 strategy as a retrospective. |
| [SP 800-38B, CMAC Mode for Authentication](https://csrc.nist.gov/pubs/sp/800/38/b/upd1/final), NIST, May 2005 with October 6, 2016 updates | Held-out | 21 / 21 | 135 | The title page confirms the update. Physical p.3 states the report's U.S. copyright status. Credit Morris Dworkin, NIST, the report number and update, and keep the agency mark outside evidence. |
| [Streamgaging from the National Streamflow Information Program](https://pubs.usgs.gov/publication/fs20053131), USGS Fact Sheet 2005–3131, March 2007 | Held-out | 4 / 4 | 64 | USGS agency-authored text. The visible photo credits on physical p.3 identify Michael Nolan, USGS. Credit S. A. Olson, J. M. Norris, USGS, the report number, year and source. Keep marks and imagery outside evidence. |

The private validation record contains the exact HTTPS download URLs, SHA-256 values, page and text counts, attribution, and page-level review notes. The review covers local evaluation. No whole-file redistribution or outside-provider processing was authorized. [GOV.UK reuse policy](https://www.gov.uk/help/reuse-govuk-content) · [OGL v3](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/) · [NIST Technical Series policy](https://www.nist.gov/open/copyright-fair-use-and-licensing-statements-srd-data-software-and-technical-series-publications) · [USGS copyrights and credits](https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits)

## Physical provenance and visual evidence limits

Each new PDF was validated with the production 500-character chunk size and 100-character overlap. Chunk text, per-page index, character bounds, and 1-based physical pages matched direct extraction. All 45 new pages round-tripped through temporary SQLite. No new textless pages or Unicode replacement characters were detected. The page-text export contains 748 records to preserve all physical positions.

Poppler renders and extracted text were compared for 15 selected physical pages, including every new USGS page. Poppler emitted CMAC font warnings and produced the samples. In particular:

- Strategy physical p.2 and the annex need careful column and reporting-period checks. The impact table sampled on p.12 needs row, column, and note-marker review.
- CMAC physical pp.12, 14 and 17 contain pseudocode, diagram labels or equations whose spatial relationships are unreliable in flat text. The p.14 extraction also joins watermark text to prose.
- The USGS fact sheet interleaves columns, labels and captions. Verify units and qualifiers visually as a unit, especially on physical p.2. Exclude diagram-, map-, and graph-only facts from flat-text evidence.

The private evidence exclusions carry forward the nine previously textless pages, all earlier layout flags, and the new restrictions. These are review constraints for future evidence selection. No passage or question was approved in this phase.

## Split and leakage

The manifest has 20 unique IDs, filenames and SHA-256 hashes. The split assignments are complete and disjoint. Evaluation strategy stays with development evaluation guidance. CMAC and the streamgaging fact sheet stay with their respective held-out cryptography and hydrology families. The edition check found no overlapping edition among the accepted PDFs.

The normalized eight-word sequence screen compared all 190 document pairs and screened page pairs across the split and within-split pairs involving new documents. The maximum cross-split document Jaccard similarity was about 0.30%. Manual inspection classified all nine flagged page pairs, including five cross-split pairs, as publisher front matter. The flags are retained for evidence exclusion. The lexical screen cannot detect all paraphrased duplication.

## Offline validation

The existing manifest validator independently returned **20 PDFs, 748 pages. Integrity verified.** Offline regression tests returned **23 passed and 1 skipped**. The skipped test requires live Qdrant.

The new manifest, split assignments, text and validation artifacts are local under the ignored private directory. This workspace has no Git metadata for an index check. The synthetic fixtures, smoke-test results and Langfuse settings were preserved. No questions, paid API calls, judges, tuning or benchmark experiments ran. The corpus-count and split gaps are closed. Human evidence review and benchmark construction remain pending corpus approval.

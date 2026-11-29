# Phase 7B corpus validation

Validated on 23 November 2026. **8 PDFs accepted, 12 skipped for reuse issues, 0 rejected for technical failures.** The accepted corpus contains **177 physical pages**, all with extractable text, and **1,246 chunks**. It falls short of the 20-PDF and 200-page targets. The proposed document split now has one accepted development PDF and seven held-out PDFs. The development side cannot support the planned multi-document items.

All 20 candidates came from HTTPS endpoints operated by NIST or USGS. Publisher author records and PDF title pages, notices, and text-accessible asset credits informed the rights decisions. The skipped originals are isolated in local staging for audit. The accepted manifest references only the eight PDFs in the separate local corpus folder. The workspace ignore rules cover the entire private directory. This checkout has no Git metadata for an index check.

Reuse scope is local evaluation of agency-authored text. Acceptance does not clear embedded assets for redistribution. The review used extracted text and credits. It did not establish rights for individual uncredited images. [NIST Technical Series policy](https://www.nist.gov/open/copyright-fair-use-and-licensing-statements-srd-data-software-and-technical-series-publications) · [USGS copyrights and credits](https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits)

## Document decisions

Page numbers in the rights findings are 1-based physical PDF pages. Counts for skipped candidates are excluded from the accepted totals.

| Document | Proposed split | Decision | Physical pages | Text pages | Chunks | Finding |
| --- | --- | --- | ---: | ---: | ---: | --- |
| [nist-tn1297](https://www.nist.gov/publications/guidelines-evaluating-and-expressing-uncertainty-nist-measurement-results-1994-edition) | Development | accepted | 25 | 25 | 319 | Agency-authored text cleared for local use. |
| [nist-tn1900](https://www.nist.gov/publications/simple-guide-evaluating-and-expressing-uncertainty-nist-measurement-results) | Development | skipped | 105 | 105 | 7967 | p.25 contains a table adapted from Butler and Molloy, with reuse terms unresolved |
| [nist-sp811](https://www.nist.gov/pml/special-publication-811) | Development | skipped | 90 | 89 | 876 | p.52 credits copyrighted IEEE material reproduced with permission No text on physical pages 2. |
| [nist-tn2266](https://www.nist.gov/publications/plumbing-system-models-set-reference-buildings) | Development | skipped | 60 | 59 | 350 | pp.23–60 contain copyrighted Louviere, Stratton & Yokel drawings No text on physical pages 21. |
| [usgs-cir1323](https://pubs.usgs.gov/circ/1323/) | Development | skipped | 79 | 78 | 911 | pp.30–31 credit figures reprinted with permission from external organizations No text on physical pages 6. |
| [usgs-cir1385](https://pubs.usgs.gov/circ/1385/) | Development | skipped | 132 | 131 | 1336 | p.46 credits City of Austin content used with permission No text on physical pages 2. |
| [usgs-cir1405](https://pubs.usgs.gov/circ/1405/) | Development | skipped | 64 | 64 | 1022 | p.2 and later pages credit third-party photos used with permission |
| [usgs-cir1441](https://pubs.usgs.gov/publication/cir1441) | Development | skipped | 76 | 74 | 1180 | p.2 credits Google imagery and later pages contain third-party photos used with permission No text on physical pages 8, 74. |
| [nist-sp800-145](https://csrc.nist.gov/pubs/sp/800/145/final) | Held-out | accepted | 7 | 7 | 34 | Agency-authored text cleared for local use. |
| [nist-fips197](https://csrc.nist.gov/pubs/fips/197/final) | Held-out | accepted | 46 | 46 | 249 | Agency-authored text cleared for local use. |
| [nist-fips180-4](https://csrc.nist.gov/pubs/fips/180-4/upd1/final) | Held-out | accepted | 36 | 36 | 155 | Agency-authored text cleared for local use. |
| [nist-fips202](https://csrc.nist.gov/pubs/fips/202/final) | Held-out | accepted | 37 | 37 | 199 | Agency-authored text cleared for local use. |
| [nist-sp1190-v1](https://www.nist.gov/programs-projects/development-and-implementation-community-resilience-planning-guides) | Held-out | skipped | 126 | 124 | 1064 | p.4 identifies separately copyrighted material, with no item-level clearance established No text on physical pages 1, 126. |
| [nist-sp1190-v2](https://www.nist.gov/programs-projects/development-and-implementation-community-resilience-planning-guides) | Held-out | skipped | 274 | 272 | 2547 | p.3 identifies third-party content and p.67 credits a copyrighted university figure used with permission No text on physical pages 1, 274. |
| [nist-ir8231](https://www.nist.gov/publications/implementation-nist-community-resilience-planning-guide-buildings-and-infrastructure) | Held-out | skipped | 89 | 89 | 664 | multiple OpenStreetMap contributor maps, starting with the credit on p.6. Attribution and derivative-map terms were not cleared for corpus reuse |
| [nist-sp1190gb-13](https://www.nist.gov/community-resilience/publications/nist-publications) | Held-out | accepted | 18 | 18 | 149 | Agency-authored text cleared for local use. |
| [usgs-fs20083062](https://pubs.usgs.gov/publication/fs20083062) | Held-out | accepted | 4 | 4 | 79 | Agency-authored text cleared for local use. |
| [usgs-fs20193067](https://pubs.usgs.gov/publication/fs20193067) | Held-out | accepted | 4 | 4 | 62 | Agency-authored text cleared for local use. |
| [usgs-fs20163040](https://pubs.usgs.gov/publication/fs20163040) | Held-out | skipped | 4 | 4 | 69 | p.1 credits a courtesy image whose reuse status was not verified |
| [usgs-fs20233033](https://pubs.usgs.gov/publication/fs20233033/full) | Held-out | skipped | 4 | 4 | 59 | p.1 includes a graphic adapted from USGS and Orange County Register contributors, with reuse terms unresolved |

## Verification and limitations

- Reused Phase 7A PDF identity, manifest import, and validation. Reused the production extractor and its 500-character chunks with 100-character overlap. Checked page numbers, offsets, per-page indexes, and coverage against direct PyMuPDF extraction. In a temporary SQLite store, re-ingested the accepted PDFs and checked that every page excerpt round-tripped exactly against its source page.
- All accepted pages had text. No accepted page had fewer than 80 extracted characters, and no Unicode replacement characters were detected. These checks establish text coverage and provenance. They do not establish correct reading order in every multi-column passage, table, or equation. Any later evidence review must check those passages against the visual page. OCR was not run.
- The local validation JSON records publisher and PDF URLs, author credits, SHA-256, file size, physical pages, extraction metrics, and per-file licensing status. The manifest contains the accepted files and can be rechecked with the existing CLI.
- Offline regression tests for experiments, processing, and documents returned 20 passed and 1 skipped. The skipped test requires live Qdrant. Existing synthetic fixtures, smoke-test results, and Langfuse settings were preserved. No questions were generated or approved, and no benchmark, judge, or paid API calls ran.

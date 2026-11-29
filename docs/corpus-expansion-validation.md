# Phase 7B.3 corpus expansion validation

Validation completed on 23 November 2026. The expanded local corpus has **17 accepted PDFs, 703 physical pages, 694 text-bearing pages, and 5,573 chunks**. The 200-page target is met. The 20-document target remains three PDFs short.

The approved acquisition covered 12 primaries and both reserves. Seven primaries and two reserves passed. Five primaries were skipped for unresolved third-party rights. No candidate was rejected for a technical failure. The original eight PDFs were revalidated and copied byte-for-byte into a new manifest, with their original records preserved. The 12 original exclusions remain outside the accepted corpus.

## Acquisition and reuse

Each PDF came directly from an HTTPS endpoint operated by the listed publisher. The review checked title and edition, notices, credits available in the text layer, and rendered portions of complex pages. Acceptance covers local evaluation of agency-authored text. Whole-file redistribution and third-party figure reuse were outside this clearance. The accepted corpus, staged exclusions, visual samples, and extracted text are under the ignored private directory. This workspace has no Git metadata for an index check.

| Document | Split | Decision | Physical / text pages | Chunks | Rights or extraction finding |
| --- | --- | --- | ---: | ---: | --- |
| NIST TN 2119, Estimating Instrument Performance | Development | Accepted | 54 / 54 | 433 | NIST-authored. Physical p.15 interleaves mathematical expressions with a watermark. P.19 graph labels detach from curves. |
| NIST TN 2156, Metrological Traceability | Development | Skipped | 42 / 42 | 370 | Physical pp.10 and 16 quote or adapt JCGM VIM and ISO material. The source reuse scope was unresolved. |
| UK Green Book, 2026 | Development | Accepted | 86 / 85 | 634 | OGL v3 notice on physical p.2. P.36 depends on colour-coded table cells. P.46 discounting values need the correct row, year, sterling units and surrounding assumptions. |
| UK Magenta Book, May 2026 | Development | Accepted | 160 / 157 | 1,026 | GOV.UK OGL default for official text. P.57 compares two alternatives in a table with a separate footnote. P.95 is a graphic chapter divider. |
| UK Magenta Book Annex A, May 2026 | Development | Skipped | 60 / 57 | 289 | Physical pp.28–29 show a tobacco-control plot and third-party research credits. Plot reuse was unresolved. |
| UK GovS 010 Analysis v2.2 | Development | Accepted | 27 / 26 | 175 | Publication-specific OGL terms, excluding logos. P.14 analytical-cycle nodes are missing from the text layer. |
| NIST Guide Brief 1 | Held-out | Skipped | 14 / 14 | 101 | P.6 includes an adapted Ontario County GIS illustration. Reuse unresolved. |
| NIST Guide Brief 2 | Held-out | Skipped | 10 / 10 | 59 | P.9 repeats the Ontario County illustration. Reuse unresolved. |
| NIST Guide Brief 3 | Held-out | Accepted | 8 / 8 | 45 | NIST-authored. P.4 diagram depends on arrow and emphasis relationships, and p.7 contains links and running headers. |
| NIST Guide Brief 5 | Held-out | Skipped | 12 / 12 | 130 | P.8 includes an energy-dependency diagram adapted and redrawn from Hogan. Reuse unresolved. |
| USGS TM 3–A7, Stage Measurement, 2010 | Held-out | Accepted | 60 / 58 | 584 | USGS-authored prose. P.15 columns interleave, including units and datum discussion. Pp.21 and 49 have detached diagram labels. |
| USGS TM 3–A8, Discharge Measurements, 2010 | Held-out | Accepted | 106 / 104 | 1,208 | USGS-authored prose and credited predecessor USGS reports. P.17 columns interleave, p.34 loses diagram geometry, and p.69 interleaves rating formulas with the other column. |
| UK Government Analytical Evaluation Capabilities Framework, accessible PDF | Development | Accepted reserve | 9 / 9 | 85 | GOV.UK OGL default for official text. P.5 hierarchy is flattened in extraction. Only the approved accessible representation was acquired. |
| NIST Guide Brief 4 | Held-out | Accepted reserve | 16 / 16 | 137 | NIST-authored. P.5 loses colour and some column and footnote associations. P.7 interleaves caption and body text. |

The table counts skipped documents for decision auditing only. The accepted additions contribute **526 physical pages and 4,327 chunks**. The per-file validation JSON records exact URLs, SHA-256 values, sizes, text character counts, no-text pages, licensing status, attribution wording, and page-specific visual flags.

Credit agency authors, publisher, title, and source. For OGL documents use the provider's required wording if supplied, otherwise use the OGL v3 attribution statement and link. Keep agency marks, unaudited imagery, and other excluded content outside evidence. [NIST reuse policy](https://www.nist.gov/open/copyright-fair-use-and-licensing-statements-srd-data-software-and-technical-series-publications) · [USGS copyrights and credits](https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits) · [GOV.UK reuse policy](https://www.gov.uk/help/reuse-govuk-content) · [Open Government Licence v3](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/) · [JCGM VIM source](https://www.bipm.org/en/doi/10.59161/jcgm200-2012)

## Split and duplicate checks

- **Development, 6 PDFs and 16 planned questions.** TN 1297, TN 2119, the Green Book, Magenta Book, GovS 010, and the accessible evaluation capabilities framework. This preserves the metrology and UK government analysis families.
- **Held-out, 11 PDFs and 34 planned questions.** SP 800-145, FIPS 197, FIPS 180-4, FIPS 202, Guide Briefs 3, 4 and 13, both baseline USGS hazard fact sheets, and USGS 3–A7 and 3–A8. This keeps the resilience, streamgaging and cryptographic companions together.
- The final split remains one development and two held-out PDFs short of 7/13. Moving an accepted document would not close both gaps. Both sides contain plausible multi-document evidence families, with distinct claims still to be checked during later evidence review.
- The manifest passed unique ID, filename and SHA-256 checks. Edition review identified no alternative editions among accepted files. Across 66 document pairs, exact normalized eight-word sequence overlap had a maximum document Jaccard similarity of approximately 0.30%. Four page pairs crossed the screening threshold of 30 shared sequences and 25% containment. Manual review identified NIST front-matter disclaimers in all four. They are excluded from substantive evidence. This screen does not detect paraphrased duplicates.

## Offline validation and visual limits

Every accepted physical page was processed with the production extractor at 500 characters with 100 overlap. Chunk text, 1-based page numbers, per-page indices and character spans matched direct PyMuPDF extraction. All text-bearing pages round-tripped exactly through temporary SQLite. The local page-text export includes empty pages to preserve position. The existing manifest command independently rechecked the expanded corpus and the baseline.

Selected pages were rendered locally with Poppler and compared with the extractor output. Poppler emitted font and image-codestream warnings, and still produced the rendered samples. Keep the flagged formulas, diagram-only claims, interleaved column text and unreliable table cells out of evidence. Visual sampling does not approve unsampled passages. Any later excerpt requires a human comparison to the actual physical page, including table headers, units, footnotes and adjacent-page context if applicable.

**23 offline regression tests passed and 1 live Qdrant test was skipped.** No questions were generated or approved. No paid OpenAI requests, judge runs, or benchmark experiments ran. The synthetic fixtures, smoke results and Langfuse settings were preserved.

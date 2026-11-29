# Phase 7B benchmark dataset plan and readiness

Status as of 23 November 2026. This is a metadata-only acquisition proposal. Source records below link to publisher catalog or project pages. No external PDF was downloaded or admitted to the benchmark.

## Proposed corpus

Twenty candidate PDFs span measurement, water use and quality, digital standards, infrastructure resilience, and natural hazards. The mix includes short fact sheets, equation-heavy guides, statistical tables, and longer reports. Use the publisher's English report PDF for the stated edition. Page counts below are **publisher catalog counts**, not physical PDF counts. A dash means no count is asserted. The known subtotal is **258 catalog pages across six candidates**. Exact file count, physical pages, and extractable text will be verified after approval and acquisition.

| Proposed split | Document ID | Publisher source | Catalog pages |
| --- | --- | --- | ---: |
| Development | nist-tn1297 | [Measurement uncertainty guidelines, 1994](https://www.nist.gov/publications/guidelines-evaluating-and-expressing-uncertainty-nist-measurement-results-1994-edition) | — |
| Development | nist-tn1900 | [Simple Guide for Evaluating and Expressing Uncertainty](https://www.nist.gov/publications/simple-guide-evaluating-and-expressing-uncertainty-nist-measurement-results) | — |
| Development | nist-sp811 | [Guide for the Use of the International System of Units, 2008](https://www.nist.gov/pml/special-publication-811) | — |
| Development | nist-tn2266 | [Plumbing System Models for Reference Buildings](https://www.nist.gov/publications/plumbing-system-models-set-reference-buildings) | — |
| Development | usgs-cir1323 | [Ground-Water Availability in the United States](https://pubs.usgs.gov/circ/1323/) | 70 |
| Development | usgs-cir1385 | [Public-Supply-Well Vulnerability to Contamination](https://pubs.usgs.gov/circ/1385/) | 120 |
| Development | usgs-cir1405 | [Estimated U.S. Water Use in 2010](https://pubs.usgs.gov/circ/1405/) | 56 |
| Development | usgs-cir1441 | [Estimated U.S. Water Use in 2015](https://pubs.usgs.gov/publication/cir1441) | — |
| Held-out | nist-sp800-145 | [Definition of Cloud Computing](https://csrc.nist.gov/pubs/sp/800/145/final) | — |
| Held-out | nist-fips197 | [Advanced Encryption Standard, 2023 update](https://csrc.nist.gov/pubs/fips/197/final) | — |
| Held-out | nist-fips180-4 | [Secure Hash Standard, 2015](https://csrc.nist.gov/pubs/fips/180-4/upd1/final) | — |
| Held-out | nist-fips202 | [SHA-3 Standard, 2015](https://csrc.nist.gov/pubs/fips/202/final) | — |
| Held-out | nist-sp1190-v1 | [Community Resilience Planning Guide, volume I](https://www.nist.gov/programs-projects/development-and-implementation-community-resilience-planning-guides) | — |
| Held-out | nist-sp1190-v2 | [Community Resilience Planning Guide, volume II](https://www.nist.gov/programs-projects/development-and-implementation-community-resilience-planning-guides) | — |
| Held-out | nist-ir8231 | [Implementation of the Community Resilience Planning Guide](https://www.nist.gov/publications/implementation-nist-community-resilience-planning-guide-buildings-and-infrastructure) | — |
| Held-out | nist-sp1190gb-13 | [Guide Brief 13, Resilience Gaps](https://www.nist.gov/community-resilience/publications/nist-publications) | — |
| Held-out | usgs-fs20083062 | [Mount Rainier, Living Safely with a Volcano](https://pubs.usgs.gov/publication/fs20083062) | 4 |
| Held-out | usgs-fs20193067 | [USGS Earthquake Science Center](https://pubs.usgs.gov/publication/fs20193067) | 4 |
| Held-out | usgs-fs20163040 | [USGS Volcano Hazards Program](https://pubs.usgs.gov/publication/fs20163040) | 4 |
| Held-out | usgs-fs20233033 | [Comparison of USGS Earthquake and Volcano Warning Systems](https://pubs.usgs.gov/publication/fs20233033/full) | — |

### Reuse and acquisition

- NIST states that NIST-employee works are outside U.S. copyright protection and grants reprint and derivative rights to the extent it may assert foreign rights. It warns that third-party works may be protected. Credit the publication and use NIST’s requested courtesy notice when republishing. [NIST Technical Series rights policy](https://www.nist.gov/open/copyright-fair-use-and-licensing-statements-srd-data-software-and-technical-series-publications)
- USGS states that its authored material is public domain and asks for credit. It also warns that illustrations, photos, and other third-party material may have separate rights. Treat credited assets, logos, and externally authored materials separately. [USGS Publications Warehouse rights FAQ](https://pubs.usgs.gov/documentation/faq)
- Approval covers acquisition for **local evaluation**. Before fetching each item, confirm the publisher, edition, and federal authorship or an explicit applicable reuse grant from the landing record. Skip any item whose report-level rights remain unclear. After acquisition, check the file's notices before indexing or using excerpts. Exclude restricted passages and assets from the benchmark, and replace any PDF that cannot be safely scoped. Keep originals and review exports outside Git. External provider processing and public redistribution need their own rights review.
- Start with the eight development candidates. Save unmodified files under `experiments/private/pdfs/` with stable document-ID filenames. Record the selected download URL, date, edition, authoring agency, reuse policy link, document-level exceptions, and split. Then acquire held-out files into private storage controlled by the reviewer. Keep related editions and companion volumes in the same split. Use the existing `experiments.prepare import` and `validate` to compute hashes and physical page counts, then `prepare` without `--index` to validate ingestion. Inspect text extraction, page-1 provenance, and table layout. If a PDF is damaged, textless, or too large for the configured upload limit, record the reason and use an approved replacement.

## Fifty-question specification

Keep Phase 7A's official category quotas. Paraphrase and evidence synthesis are item-design requirements across those categories so the existing approval gate remains useful.

| Existing category | Development | Held-out | Design rule |
| --- | ---: | ---: | --- |
| factual | 4 | 8 | Single-document, exact supporting fact. In each split paraphrase half of these questions with vocabulary distinct from the source. |
| multi_page | 2 | 6 | Require at least two necessary spans on distinct physical pages of one PDF. |
| multi_document | 2 | 6 | Require a claim from each of at least two different PDFs. Cite both and preserve edition, date, or unit qualifiers. |
| ambiguous | 2 | 4 | Include a plausible in-scope distractor with another date, definition, or jurisdiction. Make the requested context explicit. |
| long_document | 2 | 4 | Use non-introductory evidence from a longer report. Select after physical page counts and text coverage are verified. |
| insufficient_evidence | 2 | 3 | Scope-check plausible questions that the corpus cannot answer. Record the search or disambiguation in the review note and leave positive evidence empty. |
| agent_tools | 2 | 3 | Test multi-step discovery and follow-up evidence retrieval. Score the resulting answer and evidence, and record the observed tool path. |
| **Total** | **16** | **34** | **50 proposed slots. No approved benchmark items yet.** |

For synthesis questions, require distinct, necessary spans instead of relying on current chunk IDs. Verify whether those spans occupy multiple chunks under the baseline 500/100 configuration after ingestion. Report if another configuration places them in one chunk. Aim for a difficulty mix within each split. Reviewers should reject answer wording that depends on tables or figures the extractor cannot substantiate.

Reuse `experiments.prepare propose` only after PDF validation. It produces unverified drafts, useful for locating passages. A human must rewrite weak drafts, author synthesis and abstention items, verify the answer and exact supporting spans, and record approval. Every answerable record must contain the document hash (mapped to the manifest ID), 1-based physical page, exact excerpt and offsets, expected answer, scope, category, difficulty, and review note. Resolve hashes and excerpts with `experiments.prepare approve --official` only after explicit approval. See [existing preparation commands](experiments.md).

### Separation and freeze

Keep the 2010/2015 water-use reports together and the resilience guide family together. Do not create cross-split question scopes, paraphrase pairs, or near-duplicate evidence. Because the proposed split separates topic families, held-out results also reflect topic shift. Report that limitation when interpreting differences.

After official approval, the reviewer can write the development document IDs as a JSON array and partition the approved dataset from the repository root:

```powershell
$env:PYTHONPATH = (Resolve-Path backend).Path
& backend/.venv/Scripts/python.exe -m experiments.split --dataset experiments/private/approved.json --manifest experiments/private/corpus.json --development-ids experiments/private/development-ids.json --output experiments/private/splits --confirm-human-approval
```

The splitter checks the category counts, review status, duplicate wording, and disjoint document scopes. Independently check document and question near-duplicates. Keep the held-out JSON, reviewed answers, and combined approval file restricted to a reviewer or evaluation operator. An ignored folder alone does not enforce access. Tune only with `development.json`. Freeze the dataset and corpus hashes, model, judge, prompts, chunking, top-k, and threshold before releasing `held-out.json` to the evaluator. Keep retrieval filters limited to the assigned split. Never reuse held-out errors to choose the settings for the reported final run.

## Readiness

| Item | Actual status |
| --- | --- |
| Benchmark PDFs acquired / physically checked | 0 / 0 |
| Benchmark physical pages validated | 0 |
| Benchmark questions drafted from validated PDFs | 0 |
| Benchmark questions human-reviewed / approved | 0 / 0 |
| Existing regression fixtures | 2 PDFs, 3 physical pages, 4 synthetic questions |
| Missing inputs | Approved PDFs, per-file rights checks, physical page counts, exact evidence, human review, and held-out custody |
| Existing assets | Fixtures, smoke results, Langfuse settings, and prior evaluation infrastructure preserved |

Next approval gate. Approve local acquisition of the listed candidate PDFs under the checks above. No benchmark data should be sent to an external provider during acquisition or review.

---
name: pubmed-easyscholar
description: Retrieve biomedical literature from PubMed and enrich it with EasyScholar journal metrics. Use when Codex needs PubMed searches, PMID batch lookups, biomedical literature scoping, review screening tables, journal impact factor checks, JCR/CAS partition data, EasyScholar journal rank scraping, or batch enrichment of journal names with EasyScholar metrics.
---

# PubMed EasyScholar

Use this skill to build literature tables from PubMed and attach EasyScholar journal metadata such as impact-factor-like fields, JCR/SCI partitions, CAS-style partitions, warning flags, and custom rank sets.

## Quick Start

Run the bundled script from this skill folder:

```powershell
python .\scripts\pubmed_easyscholar.py search --query "sepsis machine learning[Title/Abstract]" --max-results 100 --out-dir ".\runs\sepsis_ml"
python .\scripts\pubmed_easyscholar.py pmids --pmids "12345678,23456789" --out-dir ".\runs\pmids"
python .\scripts\pubmed_easyscholar.py journals --input ".\journals.csv" --journal-column journal --out-dir ".\runs\journals"
```

Default outputs:

- `literature_enriched.xlsx`: `papers`, `journal_metrics`, `errors`, and `run_meta` sheets.
- `summary.md`: a compact run summary, top paper table, unmatched journals, and API errors.
- `easyscholar_cache.json`: raw EasyScholar responses keyed by queried journal name.

## Workflow

1. Clarify the PubMed query or PMID/journal input. Keep PubMed syntax explicit when screening matters.
2. Prefer the script for repeatable work. Set `PUBMED_API_KEY` and `EASYSCHOLAR_SECRET_KEY`, or pass `--pubmed-api-key` and `--easyscholar-secret-key` on the command line.
3. Inspect `summary.md` first, then use the Excel workbook for filtering and downstream analysis.
4. Treat EasyScholar fields as service-defined and potentially changing. Preserve raw JSON evidence when reporting conclusions.
5. If journal metrics look sparse, retry with journal abbreviations or normalized journal names before concluding no match.

## Script Notes

- PubMed uses NCBI E-utilities with `api_key`; requests are rate-limited below the documented keyed limit.
- EasyScholar uses `GET https://www.easyscholar.cc/open/getPublicationRank` with `secretKey` and `publicationName`; requests are serialized and cached.
- The script keeps going on per-item failures and writes errors into the workbook.
- Read `references/api-notes.md` when changing API behavior, field extraction, or rate limits.

## Validation

Use these checks after editing the skill:

```powershell
python -m py_compile .\scripts\pubmed_easyscholar.py
python .\scripts\pubmed_easyscholar.py self-test --out-dir ".\runs\self_test"
python "C:\Users\joaqu\.codex\skills\.system\skill-creator\scripts\quick_validate.py" "C:\Users\joaqu\.codex\skills\pubmed-easyscholar"
```

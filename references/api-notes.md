# API Notes

## PubMed

- Base: `https://eutils.ncbi.nlm.nih.gov/entrez/eutils/`
- Search: `esearch.fcgi`, `db=pubmed`, `term`, `retmode=json`, `retmax`, `api_key`.
- Fetch: `efetch.fcgi`, `db=pubmed`, `id=<comma-separated PMIDs>`, `retmode=xml`, `api_key`.
- With an NCBI API key, keep requests below 10 requests per second. This skill uses a lower default.
- Extracted paper fields include PMID, title, abstract, authors, year, journal title, ISO abbreviation, ISSN, DOI, PMCID, MeSH terms, keywords, publication types, volume, issue, pages, and language.

## EasyScholar

- Endpoint: `https://www.easyscholar.cc/open/getPublicationRank`
- Method: `GET`
- Required params: `secretKey`, `publicationName`
- Success shape: `{"code": 200, "msg": "SUCCESS", "data": {...}}`
- Error shape: non-200 `code` or empty `data`; record these in `errors` rather than stopping the whole batch.
- The web UI notes a conservative service limit of about 2 requests per second. Keep calls serialized and cache repeated journal names.

## Field Handling

EasyScholar fields change by selected datasets and platform updates. Preserve the full raw JSON response in `easyscholar_cache.json`, dynamically flatten nested response fields into `journal_metrics`, and only derive common convenience columns when evidence exists.

Common convenience columns:

- `impact_factor`: first non-empty value from known impact-factor keys such as `sciif`, `impactFactor`, or similar flattened paths.
- `jcr_quartile`: first non-empty value from JCR/SCI partition-like keys such as `sci`, `ssci`, or `jci`.
- `cas_zone`: first non-empty value from CAS-like keys such as `sciUp`, `sciBase`, `sciUpSmall`, or `sciUpTop`.
- `sci_warning`: warning-style SCI field such as `sciwarn`.
- `core_status`: compact summary of official and selected rank fields when present.
- `custom_rank_summary`: compact summary from `customRank.rankInfo` plus `customRank.rank`.

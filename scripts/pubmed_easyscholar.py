#!/usr/bin/env python
"""Retrieve PubMed records and enrich journals with EasyScholar metrics."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import sys
import time
import traceback
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

try:
    import pandas as pd
    import requests
except ImportError as exc:  # pragma: no cover - user-facing dependency hint
    raise SystemExit(
        "Missing dependency. Install requests, pandas, and openpyxl before running this script."
    ) from exc


SCRIPT_VERSION = "0.1.0"
DEFAULT_PUBMED_API_KEY = ""
DEFAULT_EASYSCHOLAR_SECRET_KEY = ""
PUBMED_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
EASYSCHOLAR_URL = "https://www.easyscholar.cc/open/getPublicationRank"


@dataclass
class Stats:
    pubmed_requests: int = 0
    easyscholar_requests: int = 0


class ErrorLog:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def add(self, stage: str, item: str, message: str, details: Any = None) -> None:
        self.rows.append(
            {
                "timestamp": now_iso(),
                "stage": stage,
                "item": redact_text(item),
                "message": redact_text(message),
                "details": redact_text(to_cell(details)),
            }
        )


class RateLimiter:
    def __init__(self, requests_per_second: float) -> None:
        self.min_interval = 0.0 if requests_per_second <= 0 else 1.0 / requests_per_second
        self._last = 0.0

    def wait(self) -> None:
        if self.min_interval <= 0:
            return
        now = time.monotonic()
        elapsed = now - self._last
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last = time.monotonic()


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def to_cell(value: Any) -> str:
    if value is None:
        return "NA"
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    text = str(value)
    return text if text.strip() else "NA"


def redact_text(value: Any) -> str:
    text = str(value)
    secret_values = {
        DEFAULT_PUBMED_API_KEY,
        DEFAULT_EASYSCHOLAR_SECRET_KEY,
        os.environ.get("PUBMED_API_KEY", ""),
        os.environ.get("EASYSCHOLAR_SECRET_KEY", ""),
    }
    for secret in secret_values:
        if secret:
            text = text.replace(secret, "<redacted>")
    text = re.sub(r"(?i)(api_key=)[^&\s,)]+", r"\1<redacted>", text)
    text = re.sub(r"(?i)(secretKey=)[^&\s,)]+", r"\1<redacted>", text)
    return text


def clean_text(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"\s+", " ", value).strip()


def elem_text(elem: ET.Element | None) -> str:
    if elem is None:
        return ""
    return clean_text("".join(elem.itertext()))


def first_non_empty(*values: Any) -> str:
    for value in values:
        text = clean_text(str(value)) if value is not None else ""
        if text:
            return text
    return "NA"


def normalize_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def normalize_journal(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def chunked(items: list[str], size: int) -> Iterable[list[str]]:
    for idx in range(0, len(items), size):
        yield items[idx : idx + size]


def http_get_json(
    session: requests.Session,
    url: str,
    params: dict[str, Any],
    *,
    stage: str,
    item: str,
    errors: ErrorLog,
    stats: Stats,
    limiter: RateLimiter,
    timeout: float,
    retries: int = 2,
) -> dict[str, Any] | None:
    for attempt in range(retries + 1):
        try:
            limiter.wait()
            if "easyscholar" in stage:
                stats.easyscholar_requests += 1
            else:
                stats.pubmed_requests += 1
            response = session.get(url, params=params, timeout=timeout)
            if response.status_code >= 500 and attempt < retries:
                time.sleep(1.0 + attempt)
                continue
            response.raise_for_status()
            return response.json()
        except Exception as exc:  # noqa: BLE001 - keep batch work alive
            if attempt < retries:
                time.sleep(1.0 + attempt)
                continue
            errors.add(stage, item, f"HTTP/JSON request failed: {exc}", traceback.format_exc())
            return None
    return None


def http_get_text(
    session: requests.Session,
    url: str,
    params: dict[str, Any],
    *,
    stage: str,
    item: str,
    errors: ErrorLog,
    stats: Stats,
    limiter: RateLimiter,
    timeout: float,
    retries: int = 2,
) -> str | None:
    for attempt in range(retries + 1):
        try:
            limiter.wait()
            stats.pubmed_requests += 1
            response = session.get(url, params=params, timeout=timeout)
            if response.status_code >= 500 and attempt < retries:
                time.sleep(1.0 + attempt)
                continue
            response.raise_for_status()
            return response.text
        except Exception as exc:  # noqa: BLE001 - keep batch work alive
            if attempt < retries:
                time.sleep(1.0 + attempt)
                continue
            errors.add(stage, item, f"HTTP/text request failed: {exc}", traceback.format_exc())
            return None
    return None


def pubmed_esearch(
    session: requests.Session,
    query: str,
    max_results: int,
    api_key: str,
    *,
    sort: str | None,
    errors: ErrorLog,
    stats: Stats,
    limiter: RateLimiter,
    timeout: float,
) -> tuple[list[str], dict[str, Any]]:
    params: dict[str, Any] = {
        "db": "pubmed",
        "term": query,
        "retmode": "json",
        "retmax": max_results,
        "tool": "pubmed_easyscholar_skill",
        "api_key": api_key,
    }
    if sort:
        params["sort"] = sort
    data = http_get_json(
        session,
        f"{PUBMED_BASE}/esearch.fcgi",
        params,
        stage="pubmed_esearch",
        item=query,
        errors=errors,
        stats=stats,
        limiter=limiter,
        timeout=timeout,
    )
    if not data:
        return [], {}
    result = data.get("esearchresult", {})
    pmids = [str(x) for x in result.get("idlist", [])]
    return pmids, result


def pubmed_efetch(
    session: requests.Session,
    pmids: list[str],
    api_key: str,
    *,
    errors: ErrorLog,
    stats: Stats,
    limiter: RateLimiter,
    timeout: float,
    batch_size: int = 100,
) -> list[dict[str, Any]]:
    papers: list[dict[str, Any]] = []
    for batch in chunked(pmids, batch_size):
        params = {
            "db": "pubmed",
            "id": ",".join(batch),
            "retmode": "xml",
            "tool": "pubmed_easyscholar_skill",
            "api_key": api_key,
        }
        xml_text = http_get_text(
            session,
            f"{PUBMED_BASE}/efetch.fcgi",
            params,
            stage="pubmed_efetch",
            item=",".join(batch[:5]) + ("..." if len(batch) > 5 else ""),
            errors=errors,
            stats=stats,
            limiter=limiter,
            timeout=timeout,
        )
        if not xml_text:
            continue
        try:
            papers.extend(parse_pubmed_xml(xml_text, errors=errors))
        except Exception as exc:  # noqa: BLE001
            errors.add("pubmed_parse", ",".join(batch), f"Failed to parse PubMed XML: {exc}", traceback.format_exc())
    return papers


def parse_pubmed_xml(xml_text: str, *, errors: ErrorLog | None = None) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_text)
    papers: list[dict[str, Any]] = []
    for article_node in root.findall(".//PubmedArticle"):
        try:
            papers.append(parse_pubmed_article(article_node))
        except Exception as exc:  # noqa: BLE001
            pmid = elem_text(article_node.find("./MedlineCitation/PMID"))
            if errors:
                errors.add("pubmed_parse_article", pmid or "unknown", str(exc), traceback.format_exc())
    return papers


def parse_pubmed_article(node: ET.Element) -> dict[str, Any]:
    citation = node.find("./MedlineCitation")
    article = node.find("./MedlineCitation/Article")
    journal = article.find("./Journal") if article is not None else None
    pubmed_data = node.find("./PubmedData")

    pmid = elem_text(citation.find("./PMID") if citation is not None else None)
    journal_title = elem_text(journal.find("./Title") if journal is not None else None)
    iso_abbrev = elem_text(journal.find("./ISOAbbreviation") if journal is not None else None)
    issn = elem_text(journal.find("./ISSN") if journal is not None else None)
    title = elem_text(article.find("./ArticleTitle") if article is not None else None)

    doi = ""
    pmcid = ""
    if pubmed_data is not None:
        for article_id in pubmed_data.findall("./ArticleIdList/ArticleId"):
            id_type = (article_id.attrib.get("IdType") or "").lower()
            if id_type == "doi" and not doi:
                doi = elem_text(article_id)
            elif id_type == "pmc" and not pmcid:
                pmcid = elem_text(article_id)
    if not doi and article is not None:
        for elocation in article.findall("./ELocationID"):
            if (elocation.attrib.get("EIdType") or "").lower() == "doi":
                doi = elem_text(elocation)
                break

    abstract_parts: list[str] = []
    if article is not None:
        for abstract_text in article.findall("./Abstract/AbstractText"):
            text = elem_text(abstract_text)
            label = abstract_text.attrib.get("Label") or abstract_text.attrib.get("NlmCategory")
            if label and text:
                abstract_parts.append(f"{label}: {text}")
            elif text:
                abstract_parts.append(text)
    abstract = "\n".join(abstract_parts)

    authors: list[str] = []
    if article is not None:
        for author in article.findall("./AuthorList/Author"):
            collective = elem_text(author.find("./CollectiveName"))
            if collective:
                authors.append(collective)
                continue
            last = elem_text(author.find("./LastName"))
            initials = elem_text(author.find("./Initials"))
            full = elem_text(author.find("./ForeName"))
            if last and initials:
                authors.append(f"{last} {initials}")
            elif full or last:
                authors.append(first_non_empty(full, last))

    pub_types = []
    if article is not None:
        pub_types = [elem_text(x) for x in article.findall("./PublicationTypeList/PublicationType") if elem_text(x)]

    mesh_terms = []
    if citation is not None:
        mesh_terms = [
            elem_text(x.find("./DescriptorName"))
            for x in citation.findall("./MeshHeadingList/MeshHeading")
            if elem_text(x.find("./DescriptorName"))
        ]

    keywords = []
    if citation is not None:
        keywords = [elem_text(x) for x in citation.findall("./KeywordList/Keyword") if elem_text(x)]

    language = ""
    if article is not None:
        languages = [elem_text(x) for x in article.findall("./Language") if elem_text(x)]
        language = "; ".join(languages)

    pubdate = journal.find("./JournalIssue/PubDate") if journal is not None else None
    year = extract_year(pubdate)
    volume = elem_text(journal.find("./JournalIssue/Volume") if journal is not None else None)
    issue = elem_text(journal.find("./JournalIssue/Issue") if journal is not None else None)
    pages = elem_text(article.find("./Pagination/MedlinePgn") if article is not None else None)

    return {
        "pmid": pmid or "NA",
        "doi": doi or "NA",
        "pmcid": pmcid or "NA",
        "year": year,
        "title": title or "NA",
        "abstract": abstract or "NA",
        "authors": "; ".join(authors) or "NA",
        "journal_title": journal_title or "NA",
        "journal_iso_abbrev": iso_abbrev or "NA",
        "issn": issn or "NA",
        "volume": volume or "NA",
        "issue": issue or "NA",
        "pages": pages or "NA",
        "language": language or "NA",
        "publication_types": "; ".join(pub_types) or "NA",
        "mesh_terms": "; ".join(mesh_terms) or "NA",
        "keywords": "; ".join(keywords) or "NA",
    }


def extract_year(pubdate: ET.Element | None) -> str:
    if pubdate is None:
        return "NA"
    year = elem_text(pubdate.find("./Year"))
    if year:
        return year
    medline_date = elem_text(pubdate.find("./MedlineDate"))
    match = re.search(r"(18|19|20)\d{2}", medline_date)
    if match:
        return match.group(0)
    return "NA"


def flatten_json(value: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(value, dict):
        for key, child in value.items():
            child_key = f"{prefix}.{key}" if prefix else str(key)
            out.update(flatten_json(child, child_key))
    elif isinstance(value, list):
        if all(not isinstance(item, (dict, list)) for item in value):
            out[prefix] = "; ".join(to_cell(item) for item in value) if value else "NA"
        else:
            for idx, child in enumerate(value):
                out.update(flatten_json(child, f"{prefix}.{idx}"))
    else:
        out[prefix] = value
    return out


def query_easyscholar(
    session: requests.Session,
    publication_name: str,
    secret_key: str,
    *,
    cache: dict[str, Any],
    errors: ErrorLog,
    stats: Stats,
    limiter: RateLimiter,
    timeout: float,
) -> dict[str, Any]:
    publication_name = clean_text(publication_name)
    if publication_name in cache:
        return cache[publication_name]
    params = {"secretKey": secret_key, "publicationName": publication_name}
    response = http_get_json(
        session,
        EASYSCHOLAR_URL,
        params,
        stage="easyscholar_getPublicationRank",
        item=publication_name,
        errors=errors,
        stats=stats,
        limiter=limiter,
        timeout=timeout,
        retries=1,
    )
    entry = {
        "queried_at": now_iso(),
        "publicationName": publication_name,
        "response": response,
    }
    if isinstance(response, dict):
        code = response.get("code")
        msg = response.get("msg")
        entry["ok"] = code == 200 and bool(response.get("data"))
        if not entry["ok"]:
            errors.add("easyscholar_response", publication_name, f"EasyScholar returned code={code}, msg={msg}", response)
    else:
        entry["ok"] = False
    cache[publication_name] = entry
    return entry


def response_ok(entry: dict[str, Any]) -> bool:
    response = entry.get("response")
    return bool(entry.get("ok") and isinstance(response, dict) and response.get("data"))


def build_metric_row(
    source_journal: str,
    iso_abbreviation: str,
    entry: dict[str, Any] | None,
    *,
    matched_by: str,
    attempted_names: list[str],
) -> dict[str, Any]:
    response = entry.get("response") if entry else None
    row: dict[str, Any] = {
        "source_journal": source_journal or "NA",
        "iso_abbreviation": iso_abbreviation or "NA",
        "query_used": entry.get("publicationName", "NA") if entry else "NA",
        "attempted_names": "; ".join(attempted_names) or "NA",
        "matched": response_ok(entry or {}),
        "matched_by": matched_by or "NA",
        "easyscholar_code": response.get("code", "NA") if isinstance(response, dict) else "NA",
        "easyscholar_msg": response.get("msg", "NA") if isinstance(response, dict) else "NA",
    }
    data = response.get("data") if isinstance(response, dict) else None
    flat = flatten_json(data) if isinstance(data, dict) else {}
    prefixed_flat = {f"es_{key}": to_cell(value) for key, value in flat.items() if key}
    convenience = extract_convenience_fields(data if isinstance(data, dict) else {}, flat)
    row.update(convenience)
    row.update(prefixed_flat)
    row["raw_response_json"] = to_cell(response)
    return row


def extract_convenience_fields(data: dict[str, Any], flat: dict[str, Any]) -> dict[str, str]:
    return {
        "impact_factor": first_by_names(flat, ["sciif", "impactfactor", "impact_factor", "if"]),
        "jcr_quartile": first_by_names(flat, ["sci", "ssci", "jci", "jcr", "jcrquartile", "jcr_quartile"]),
        "cas_zone": first_by_names(flat, ["sciup", "scibase", "sciupsmall", "sciuptop", "cas", "caszone"]),
        "sci_warning": first_by_names(flat, ["sciwarn", "warning", "warn"]),
        "core_status": official_rank_summary(data),
        "custom_rank_summary": custom_rank_summary(data),
    }


def first_by_names(flat: dict[str, Any], names: list[str]) -> str:
    target = {normalize_key(name) for name in names}
    for key, value in flat.items():
        key_tail = normalize_key(key.split(".")[-1])
        if key_tail in target:
            text = to_cell(value)
            if text != "NA":
                return text
    for key, value in flat.items():
        normalized = normalize_key(key)
        if any(name in normalized for name in target):
            text = to_cell(value)
            if text != "NA":
                return text
    return "NA"


def official_rank_summary(data: dict[str, Any]) -> str:
    official = data.get("officialRank") if isinstance(data, dict) else {}
    if not isinstance(official, dict):
        return "NA"
    entries: list[str] = []
    preferred = [
        "sciif",
        "sci",
        "ssci",
        "jci",
        "sciUp",
        "sciBase",
        "sciUpSmall",
        "sciUpTop",
        "sciwarn",
        "cscd",
        "cssci",
        "ei",
        "ahci",
        "esi",
        "cpu",
    ]
    for group_name in ("select", "all"):
        group = official.get(group_name)
        if not isinstance(group, dict):
            continue
        for key in preferred:
            value = group.get(key)
            text = to_cell(value)
            if text != "NA":
                entries.append(f"{group_name}.{key}={text}")
    return "; ".join(dict.fromkeys(entries)) or "NA"


def custom_rank_summary(data: dict[str, Any]) -> str:
    custom = data.get("customRank") if isinstance(data, dict) else {}
    if not isinstance(custom, dict):
        return "NA"
    rank_info = custom.get("rankInfo") or []
    rank_values = custom.get("rank") or []
    if not isinstance(rank_info, list) or not isinstance(rank_values, list):
        return "NA"

    info_by_uuid = {
        str(item.get("uuid")): item
        for item in rank_info
        if isinstance(item, dict) and item.get("uuid") is not None
    }
    rank_field = {
        "1": "oneRankText",
        "2": "twoRankText",
        "3": "threeRankText",
        "4": "fourRankText",
        "5": "fiveRankText",
    }
    summaries: list[str] = []
    for value in rank_values:
        parts = str(value).split("&&&")
        if len(parts) < 2:
            continue
        uuid, rank_code = parts[0], parts[-1]
        info = info_by_uuid.get(uuid, {})
        abb = to_cell(info.get("abbName", uuid))
        label = to_cell(info.get(rank_field.get(rank_code, ""), rank_code))
        summaries.append(f"{abb} {label}".strip())
    return "; ".join(summaries) or "NA"


def enrich_journals(
    session: requests.Session,
    journal_records: list[dict[str, str]],
    secret_key: str,
    *,
    errors: ErrorLog,
    stats: Stats,
    limiter: RateLimiter,
    timeout: float,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    cache: dict[str, Any] = {}
    metric_rows: list[dict[str, Any]] = []
    metrics_by_source: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()

    for record in journal_records:
        source = clean_text(record.get("source_journal", ""))
        iso = clean_text(record.get("iso_abbreviation", ""))
        if not source or source == "NA":
            continue
        norm = normalize_journal(source)
        if norm in seen:
            continue
        seen.add(norm)

        attempted: list[str] = []
        entry = query_easyscholar(
            session,
            source,
            secret_key,
            cache=cache,
            errors=errors,
            stats=stats,
            limiter=limiter,
            timeout=timeout,
        )
        attempted.append(source)
        matched_by = "journal_title"

        if not response_ok(entry) and iso and normalize_journal(iso) != norm:
            iso_entry = query_easyscholar(
                session,
                iso,
                secret_key,
                cache=cache,
                errors=errors,
                stats=stats,
                limiter=limiter,
                timeout=timeout,
            )
            attempted.append(iso)
            if response_ok(iso_entry):
                entry = iso_entry
                matched_by = "iso_abbreviation"

        metric = build_metric_row(source, iso, entry, matched_by=matched_by, attempted_names=attempted)
        metric_rows.append(metric)
        metrics_by_source[norm] = metric
    return metric_rows, metrics_by_source, cache


def apply_metrics_to_papers(papers: list[dict[str, Any]], metrics_by_source: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    for paper in papers:
        metric = metrics_by_source.get(normalize_journal(str(paper.get("journal_title", ""))), {})
        for key in (
            "query_used",
            "matched",
            "matched_by",
            "easyscholar_code",
            "easyscholar_msg",
            "impact_factor",
            "jcr_quartile",
            "cas_zone",
            "sci_warning",
            "core_status",
            "custom_rank_summary",
        ):
            paper[f"journal_{key}"] = metric.get(key, "NA")
    return papers


def journal_records_from_papers(papers: list[dict[str, Any]]) -> list[dict[str, str]]:
    records: list[dict[str, str]] = []
    for paper in papers:
        records.append(
            {
                "source_journal": str(paper.get("journal_title", "")),
                "iso_abbreviation": str(paper.get("journal_iso_abbrev", "")),
            }
        )
    return records


def load_journal_records(input_path: Path, journal_column: str) -> list[dict[str, str]]:
    if input_path.suffix.lower() in {".xlsx", ".xls"}:
        df = pd.read_excel(input_path)
    else:
        df = pd.read_csv(input_path)
    if journal_column not in df.columns:
        available = ", ".join(str(col) for col in df.columns)
        raise SystemExit(f"Column '{journal_column}' not found. Available columns: {available}")
    records: list[dict[str, str]] = []
    iso_column = next((col for col in ("iso_abbreviation", "journal_iso_abbrev", "iso", "abbrev") if col in df.columns), None)
    for _, row in df.iterrows():
        records.append(
            {
                "source_journal": clean_text(str(row.get(journal_column, ""))),
                "iso_abbreviation": clean_text(str(row.get(iso_column, ""))) if iso_column else "",
            }
        )
    return records


def ensure_out_dir(path: str | None) -> Path:
    if path:
        out_dir = Path(path)
    else:
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = Path(f"pubmed_easyscholar_run_{stamp}")
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def normalize_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: to_cell(value) for key, value in row.items()} for row in rows]


def ordered_df(rows: list[dict[str, Any]], preferred: list[str]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=preferred)
    df = pd.DataFrame(normalize_rows(rows))
    ordered = [col for col in preferred if col in df.columns] + [col for col in df.columns if col not in preferred]
    return df[ordered].fillna("NA")


def write_outputs(
    out_dir: Path,
    *,
    papers: list[dict[str, Any]],
    journal_metrics: list[dict[str, Any]],
    errors: ErrorLog,
    meta: dict[str, Any],
    cache: dict[str, Any],
) -> None:
    xlsx_path = out_dir / "literature_enriched.xlsx"
    summary_path = out_dir / "summary.md"
    cache_path = out_dir / "easyscholar_cache.json"

    paper_preferred = [
        "pmid",
        "doi",
        "pmcid",
        "year",
        "title",
        "authors",
        "journal_title",
        "journal_iso_abbrev",
        "journal_impact_factor",
        "journal_jcr_quartile",
        "journal_cas_zone",
        "journal_sci_warning",
        "journal_core_status",
        "journal_custom_rank_summary",
        "abstract",
        "mesh_terms",
        "keywords",
    ]
    metric_preferred = [
        "source_journal",
        "iso_abbreviation",
        "query_used",
        "matched",
        "matched_by",
        "impact_factor",
        "jcr_quartile",
        "cas_zone",
        "sci_warning",
        "core_status",
        "custom_rank_summary",
        "easyscholar_code",
        "easyscholar_msg",
    ]
    meta_rows = [{"key": key, "value": to_cell(value)} for key, value in meta.items()]

    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        ordered_df(papers, paper_preferred).to_excel(writer, sheet_name="papers", index=False)
        ordered_df(journal_metrics, metric_preferred).to_excel(writer, sheet_name="journal_metrics", index=False)
        ordered_df(errors.rows, ["timestamp", "stage", "item", "message", "details"]).to_excel(
            writer, sheet_name="errors", index=False
        )
        ordered_df(meta_rows, ["key", "value"]).to_excel(writer, sheet_name="run_meta", index=False)
        for worksheet in writer.book.worksheets:
            worksheet.freeze_panes = "A2"
            worksheet.auto_filter.ref = worksheet.dimensions
            for col_cells in worksheet.columns:
                values = [str(cell.value) for cell in col_cells[:50] if cell.value is not None]
                width = min(max([len(v) for v in values] + [10]) + 2, 60)
                worksheet.column_dimensions[col_cells[0].column_letter].width = width

    with cache_path.open("w", encoding="utf-8") as handle:
        json.dump(cache, handle, ensure_ascii=False, indent=2, sort_keys=True)

    summary_path.write_text(
        build_summary_markdown(meta=meta, papers=papers, journal_metrics=journal_metrics, errors=errors.rows),
        encoding="utf-8",
    )


def build_summary_markdown(
    *,
    meta: dict[str, Any],
    papers: list[dict[str, Any]],
    journal_metrics: list[dict[str, Any]],
    errors: list[dict[str, Any]],
) -> str:
    lines: list[str] = ["# PubMed EasyScholar Run", ""]
    for key in ("mode", "query", "pmids", "input", "max_results", "started_at", "finished_at", "paper_count", "journal_count"):
        if key in meta:
            lines.append(f"- **{key}**: {to_cell(meta[key])}")
    lines.append(f"- **error_count**: {len(errors)}")
    lines.append("")

    if papers:
        lines.append("## Papers")
        lines.append("")
        lines.append(
            markdown_table(
                papers,
                ["pmid", "year", "title", "journal_title", "journal_impact_factor", "journal_jcr_quartile", "journal_cas_zone"],
                max_rows=25,
            )
        )
        lines.append("")

    if journal_metrics:
        lines.append("## Journal Metrics")
        lines.append("")
        lines.append(
            markdown_table(
                journal_metrics,
                ["source_journal", "query_used", "matched", "impact_factor", "jcr_quartile", "cas_zone", "sci_warning"],
                max_rows=50,
            )
        )
        lines.append("")

        unmatched = [row for row in journal_metrics if str(row.get("matched", "")).lower() != "true"]
        if unmatched:
            lines.append("## Unmatched Journals")
            lines.append("")
            lines.append(markdown_table(unmatched, ["source_journal", "attempted_names", "easyscholar_code", "easyscholar_msg"], 50))
            lines.append("")

    if errors:
        lines.append("## Errors")
        lines.append("")
        lines.append(markdown_table(errors, ["timestamp", "stage", "item", "message"], max_rows=50))
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def markdown_table(rows: list[dict[str, Any]], columns: list[str], max_rows: int) -> str:
    shown = rows[:max_rows]
    header = "| " + " | ".join(columns) + " |"
    divider = "| " + " | ".join(["---"] * len(columns)) + " |"
    body = []
    for row in shown:
        body.append("| " + " | ".join(markdown_cell(row.get(col, "NA")) for col in columns) + " |")
    if len(rows) > max_rows:
        body.append("| " + " | ".join(["..."] * len(columns)) + " |")
    return "\n".join([header, divider] + body)


def markdown_cell(value: Any) -> str:
    text = to_cell(value).replace("\n", " ").replace("|", "\\|")
    return text if len(text) <= 140 else text[:137] + "..."


def parse_pmids(value: str) -> list[str]:
    pmids = [item.strip() for item in re.split(r"[,;\s]+", value) if item.strip()]
    invalid = [pmid for pmid in pmids if not pmid.isdigit()]
    if invalid:
        raise SystemExit(f"Invalid PMID(s): {', '.join(invalid)}")
    return list(dict.fromkeys(pmids))


def build_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": "pubmed-easyscholar-skill/0.1 (+https://www.ncbi.nlm.nih.gov/books/NBK25497/)",
            "Accept": "application/json, text/xml;q=0.9, */*;q=0.8",
        }
    )
    return session


def require_secret(value: str, env_name: str, option_name: str) -> None:
    if not value:
        raise SystemExit(f"Missing {env_name}. Set ${env_name} or pass {option_name}.")


def run_search_or_pmids(args: argparse.Namespace) -> int:
    require_secret(args.pubmed_api_key, "PUBMED_API_KEY", "--pubmed-api-key")
    require_secret(args.easyscholar_secret_key, "EASYSCHOLAR_SECRET_KEY", "--easyscholar-secret-key")
    started_at = now_iso()
    out_dir = ensure_out_dir(args.out_dir)
    errors = ErrorLog()
    stats = Stats()
    session = build_session()
    pubmed_limiter = RateLimiter(args.pubmed_rate)
    easy_limiter = RateLimiter(1.0 / args.easy_delay if args.easy_delay > 0 else 0)

    if args.command == "search":
        pmids, esearch_result = pubmed_esearch(
            session,
            args.query,
            args.max_results,
            args.pubmed_api_key,
            sort=args.sort,
            errors=errors,
            stats=stats,
            limiter=pubmed_limiter,
            timeout=args.timeout,
        )
        query_text = args.query
    else:
        pmids = parse_pmids(args.pmids)
        esearch_result = {}
        query_text = ""

    papers = pubmed_efetch(
        session,
        pmids,
        args.pubmed_api_key,
        errors=errors,
        stats=stats,
        limiter=pubmed_limiter,
        timeout=args.timeout,
        batch_size=args.batch_size,
    )

    journal_metrics, metrics_by_source, cache = enrich_journals(
        session,
        journal_records_from_papers(papers),
        args.easyscholar_secret_key,
        errors=errors,
        stats=stats,
        limiter=easy_limiter,
        timeout=args.timeout,
    )
    apply_metrics_to_papers(papers, metrics_by_source)

    meta = {
        "script_version": SCRIPT_VERSION,
        "mode": args.command,
        "query": query_text or "NA",
        "pmids": ",".join(pmids) or "NA",
        "max_results": getattr(args, "max_results", "NA"),
        "pubmed_reported_count": esearch_result.get("count", "NA"),
        "pubmed_query_translation": esearch_result.get("querytranslation", "NA"),
        "started_at": started_at,
        "finished_at": now_iso(),
        "paper_count": len(papers),
        "journal_count": len(journal_metrics),
        "pubmed_requests": stats.pubmed_requests,
        "easyscholar_requests": stats.easyscholar_requests,
        "out_dir": str(out_dir.resolve()),
    }
    write_outputs(out_dir, papers=papers, journal_metrics=journal_metrics, errors=errors, meta=meta, cache=cache)
    print(f"Wrote {out_dir / 'literature_enriched.xlsx'}")
    print(f"Wrote {out_dir / 'summary.md'}")
    return 0 if not errors.rows else 1


def run_journals(args: argparse.Namespace) -> int:
    require_secret(args.easyscholar_secret_key, "EASYSCHOLAR_SECRET_KEY", "--easyscholar-secret-key")
    started_at = now_iso()
    out_dir = ensure_out_dir(args.out_dir)
    errors = ErrorLog()
    stats = Stats()
    session = build_session()
    records = load_journal_records(Path(args.input), args.journal_column)
    easy_limiter = RateLimiter(1.0 / args.easy_delay if args.easy_delay > 0 else 0)
    journal_metrics, _metrics_by_source, cache = enrich_journals(
        session,
        records,
        args.easyscholar_secret_key,
        errors=errors,
        stats=stats,
        limiter=easy_limiter,
        timeout=args.timeout,
    )
    meta = {
        "script_version": SCRIPT_VERSION,
        "mode": "journals",
        "input": str(Path(args.input).resolve()),
        "journal_column": args.journal_column,
        "started_at": started_at,
        "finished_at": now_iso(),
        "paper_count": 0,
        "journal_count": len(journal_metrics),
        "pubmed_requests": stats.pubmed_requests,
        "easyscholar_requests": stats.easyscholar_requests,
        "out_dir": str(out_dir.resolve()),
    }
    write_outputs(out_dir, papers=[], journal_metrics=journal_metrics, errors=errors, meta=meta, cache=cache)
    print(f"Wrote {out_dir / 'literature_enriched.xlsx'}")
    print(f"Wrote {out_dir / 'summary.md'}")
    return 0 if not errors.rows else 1


def run_self_test(args: argparse.Namespace) -> int:
    out_dir = ensure_out_dir(args.out_dir)
    errors = ErrorLog()
    papers = parse_pubmed_xml(SAMPLE_PUBMED_XML, errors=errors)
    entry = {
        "queried_at": now_iso(),
        "publicationName": "Journal of Clinical Investigation",
        "ok": True,
        "response": SAMPLE_EASYSCHOLAR_RESPONSE,
    }
    metric = build_metric_row(
        "Journal of Clinical Investigation",
        "J Clin Invest",
        entry,
        matched_by="journal_title",
        attempted_names=["Journal of Clinical Investigation"],
    )
    apply_metrics_to_papers(papers, {normalize_journal("Journal of Clinical Investigation"): metric})
    meta = {
        "script_version": SCRIPT_VERSION,
        "mode": "self-test",
        "started_at": now_iso(),
        "finished_at": now_iso(),
        "paper_count": len(papers),
        "journal_count": 1,
        "pubmed_requests": 0,
        "easyscholar_requests": 0,
        "out_dir": str(out_dir.resolve()),
    }
    write_outputs(
        out_dir,
        papers=papers,
        journal_metrics=[metric],
        errors=errors,
        meta=meta,
        cache={"Journal of Clinical Investigation": entry},
    )
    assert papers[0]["pmid"] == "12345678"
    assert papers[0]["doi"] == "10.1000/example"
    assert metric["impact_factor"] == "15.9"
    assert metric["jcr_quartile"] == "Q1"
    print(f"Self-test passed. Wrote {out_dir}")
    return 0


def add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--out-dir", default=None, help="Directory for Excel, Markdown, and cache outputs.")
    parser.add_argument(
        "--pubmed-api-key",
        default=os.environ.get("PUBMED_API_KEY", DEFAULT_PUBMED_API_KEY),
        help="NCBI API key. Defaults to PUBMED_API_KEY.",
    )
    parser.add_argument(
        "--easyscholar-secret-key",
        default=os.environ.get("EASYSCHOLAR_SECRET_KEY", DEFAULT_EASYSCHOLAR_SECRET_KEY),
        help="EasyScholar secret key. Defaults to EASYSCHOLAR_SECRET_KEY.",
    )
    parser.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout in seconds.")
    parser.add_argument("--easy-delay", type=float, default=0.55, help="Delay between EasyScholar calls in seconds.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    search = subparsers.add_parser("search", help="Search PubMed, fetch records, and enrich journals.")
    add_common_args(search)
    search.add_argument("--query", required=True, help="PubMed query string.")
    search.add_argument("--max-results", type=int, default=100, help="Maximum PubMed records to retrieve.")
    search.add_argument("--sort", default=None, help="Optional PubMed sort value, e.g. relevance or pub+date.")
    search.add_argument("--pubmed-rate", type=float, default=8.0, help="Maximum PubMed requests per second.")
    search.add_argument("--batch-size", type=int, default=100, help="PMIDs per EFetch request.")
    search.set_defaults(func=run_search_or_pmids)

    pmids = subparsers.add_parser("pmids", help="Fetch specific PMIDs and enrich journals.")
    add_common_args(pmids)
    pmids.add_argument("--pmids", required=True, help="Comma, semicolon, space, or newline separated PMIDs.")
    pmids.add_argument("--pubmed-rate", type=float, default=8.0, help="Maximum PubMed requests per second.")
    pmids.add_argument("--batch-size", type=int, default=100, help="PMIDs per EFetch request.")
    pmids.set_defaults(func=run_search_or_pmids)

    journals = subparsers.add_parser("journals", help="Enrich journal names from a CSV/XLSX file.")
    add_common_args(journals)
    journals.add_argument("--input", required=True, help="CSV or XLSX file containing journal names.")
    journals.add_argument("--journal-column", default="journal", help="Column with journal names.")
    journals.set_defaults(func=run_journals)

    self_test = subparsers.add_parser("self-test", help="Run offline parser/output smoke test.")
    self_test.add_argument("--out-dir", default=None, help="Directory for self-test outputs.")
    self_test.set_defaults(func=run_self_test)
    return parser


SAMPLE_PUBMED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <PMID>12345678</PMID>
      <Article>
        <Journal>
          <ISSN>0021-9738</ISSN>
          <JournalIssue>
            <Volume>130</Volume>
            <Issue>1</Issue>
            <PubDate><Year>2024</Year></PubDate>
          </JournalIssue>
          <Title>Journal of Clinical Investigation</Title>
          <ISOAbbreviation>J Clin Invest</ISOAbbreviation>
        </Journal>
        <ArticleTitle>Example clinical machine learning article</ArticleTitle>
        <Pagination><MedlinePgn>1-10</MedlinePgn></Pagination>
        <ELocationID EIdType="doi">10.1000/example</ELocationID>
        <Abstract>
          <AbstractText Label="BACKGROUND">A short background.</AbstractText>
          <AbstractText Label="METHODS">A short method.</AbstractText>
        </Abstract>
        <AuthorList>
          <Author><LastName>Smith</LastName><Initials>J</Initials></Author>
          <Author><LastName>Zhang</LastName><Initials>Y</Initials></Author>
        </AuthorList>
        <Language>eng</Language>
        <PublicationTypeList>
          <PublicationType>Journal Article</PublicationType>
        </PublicationTypeList>
      </Article>
      <MeshHeadingList>
        <MeshHeading><DescriptorName>Sepsis</DescriptorName></MeshHeading>
      </MeshHeadingList>
      <KeywordList><Keyword>machine learning</Keyword></KeywordList>
    </MedlineCitation>
    <PubmedData>
      <ArticleIdList>
        <ArticleId IdType="pubmed">12345678</ArticleId>
        <ArticleId IdType="pmc">PMC1234567</ArticleId>
        <ArticleId IdType="doi">10.1000/example</ArticleId>
      </ArticleIdList>
    </PubmedData>
  </PubmedArticle>
</PubmedArticleSet>
"""


SAMPLE_EASYSCHOLAR_RESPONSE = {
    "code": 200,
    "msg": "SUCCESS",
    "data": {
        "officialRank": {
            "all": {
                "sciif": "15.9",
                "sci": "Q1",
                "sciUp": "1",
                "sciwarn": "none",
            },
            "select": {
                "sci": "Q1",
                "sciUp": "1",
            },
        },
        "customRank": {
            "rankInfo": [
                {
                    "uuid": "abc",
                    "abbName": "custom",
                    "oneRankText": "A",
                    "twoRankText": "B",
                    "threeRankText": "C",
                    "fourRankText": "D",
                    "fiveRankText": "E",
                }
            ],
            "rank": ["abc&&&1"],
        },
    },
}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

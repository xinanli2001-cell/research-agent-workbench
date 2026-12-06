"""Small, explicit metadata search adapters for Crossref, arXiv, OpenAlex,
Semantic Scholar and PubMed.  Provider choice follows paper-search-mcp and
PaperQA2's multi-provider metadata idea; the adapters are independent code.

Search results are metadata or abstracts only.  The adapter never labels a
record as a full text source and keeps the provider payload for later audit.
"""

from __future__ import annotations

import html
import ipaddress
import re
import socket
from typing import Any
from urllib.parse import urljoin, urlsplit
import xml.etree.ElementTree as ET

import httpx


CROSSREF_URL = "https://api.crossref.org/works"
ARXIV_URL = "https://export.arxiv.org/api/query"
OPENALEX_URL = "https://api.openalex.org/works"
S2_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
PUBMED_SEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
PUBMED_FETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
PROVIDERS = ("crossref", "arxiv", "openalex", "semantic_scholar", "pubmed")
DEFAULT_PROVIDERS = ("crossref", "arxiv")
DEFAULT_TIMEOUT = 12.0
MAX_LIMIT = 20


def _bounded_limit(limit: int) -> int:
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be an integer") from exc
    if value < 1:
        raise ValueError("limit must be at least 1")
    return min(value, MAX_LIMIT)


def _clean_text(value: Any) -> str:
    if isinstance(value, list):
        value = " ".join(str(v) for v in value)
    text = html.unescape(str(value or ""))
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()


def _error(provider: str, exc: Exception) -> dict[str, Any]:
    uncertain = isinstance(exc, (httpx.TimeoutException, httpx.TransportError))
    return {
        "provider": provider,
        "code": "timeout" if isinstance(exc, httpx.TimeoutException) else "request_error",
        "message": str(exc) or exc.__class__.__name__,
        "uncertain": uncertain,
    }


def _crossref(response: httpx.Response, limit: int) -> list[dict[str, Any]]:
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}")
    payload = response.json()
    message = payload.get("message", {}) if isinstance(payload, dict) else {}
    items = message.get("items", []) if isinstance(message, dict) else []
    raw = response.text
    results: list[dict[str, Any]] = []
    for item in items[:limit]:
        if not isinstance(item, dict):
            continue
        title = _clean_text((item.get("title") or [""])[0])
        doi = str(item.get("DOI") or "").strip() or None
        url = str(item.get("URL") or (f"https://doi.org/{doi}" if doi else "")).strip() or None
        abstract = _clean_text(item.get("abstract"))
        results.append(
            {
                "title": title or "Untitled Crossref work",
                "doi": doi,
                "url": url,
                "content": abstract,
                "read_scope": "abstract" if abstract else "metadata",
                "kind": "literature_metadata",
                "metadata": {
                    "provider": "crossref",
                    "provider_raw": raw,
                    "published": item.get("published") or item.get("published-print") or item.get("issued"),
                    "authors": item.get("author", []),
                    "container_title": item.get("container-title", []),
                    "type": item.get("type"),
                },
            }
        )
    return results


def _arxiv(response: httpx.Response, limit: int) -> list[dict[str, Any]]:
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}")
    raw = response.text
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError("arXiv returned malformed Atom XML") from exc
    ns = {"a": "http://www.w3.org/2005/Atom"}
    results: list[dict[str, Any]] = []
    for entry in root.findall("a:entry", ns)[:limit]:
        ident = _clean_text(entry.findtext("a:id", default="", namespaces=ns))
        doi = None
        pdf_url = None
        for link in entry.findall("a:link", ns):
            title_attr = link.attrib.get("title", "").lower()
            if title_attr == "doi":
                doi = link.attrib.get("href")
            elif title_attr == "pdf" or link.attrib.get("type") == "application/pdf":
                pdf_url = link.attrib.get("href")
        if not pdf_url and "/abs/" in ident:
            pdf_url = ident.replace("http://", "https://").replace("/abs/", "/pdf/")
        elif pdf_url and pdf_url.startswith("http://arxiv.org/"):
            pdf_url = "https://" + pdf_url[len("http://"):]
        abstract = _clean_text(entry.findtext("a:summary", default="", namespaces=ns))
        authors = [
            _clean_text(author.findtext("a:name", default="", namespaces=ns))
            for author in entry.findall("a:author", ns)
        ]
        results.append(
            {
                "title": _clean_text(entry.findtext("a:title", default="", namespaces=ns)) or "Untitled arXiv work",
                "doi": doi,
                "url": ident or None,
                "content": abstract,
                "read_scope": "abstract" if abstract else "metadata",
                "kind": "literature_metadata",
                "metadata": {
                    "provider": "arxiv",
                    "provider_raw": raw,
                    "authors": authors,
                    "published": _clean_text(entry.findtext("a:published", default="", namespaces=ns)),
                    "updated": _clean_text(entry.findtext("a:updated", default="", namespaces=ns)),
                    "categories": [c.attrib.get("term") for c in entry.findall("a:category", ns) if c.attrib.get("term")],
                    "open_access_url": pdf_url,
                },
            }
        )
    return results


def _openalex(response: httpx.Response, limit: int) -> list[dict[str, Any]]:
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}")
    results = []
    for item in (response.json().get("results") or [])[:limit]:
        inverted = item.get("abstract_inverted_index") or {}
        positions = sorted((pos, word) for word, places in inverted.items() for pos in places)
        abstract = _clean_text(" ".join(word for _, word in positions))
        doi = str(item.get("doi") or "").replace("https://doi.org/", "").strip() or None
        location = item.get("open_access") or {}
        results.append({
            "title": _clean_text(item.get("title") or item.get("display_name")) or "Untitled OpenAlex work",
            "doi": doi, "url": item.get("doi") or item.get("id"), "content": abstract,
            "read_scope": "abstract" if abstract else "metadata", "kind": "literature_metadata",
            "metadata": {"provider": "openalex", "openalex_id": item.get("id"), "published": item.get("publication_year"),
                         "authors": [a.get("author", {}).get("display_name") for a in (item.get("authorships") or [])[:20]],
                         "cited_by_count": item.get("cited_by_count"), "is_retracted": item.get("is_retracted"),
                         "open_access_url": location.get("oa_url"), "type": item.get("type")},
        })
    return results


def _semantic_scholar(response: httpx.Response, limit: int) -> list[dict[str, Any]]:
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}")
    results = []
    for item in (response.json().get("data") or [])[:limit]:
        ids = item.get("externalIds") or {}
        abstract = _clean_text(item.get("abstract"))
        tldr = (item.get("tldr") or {}).get("text")
        results.append({
            "title": _clean_text(item.get("title")) or "Untitled Semantic Scholar paper",
            "doi": ids.get("DOI"), "url": item.get("url"), "content": abstract,
            "read_scope": "abstract" if abstract else "metadata", "kind": "literature_metadata",
            "metadata": {"provider": "semantic_scholar", "paper_id": item.get("paperId"), "published": item.get("year"),
                         "authors": [a.get("name") for a in (item.get("authors") or [])[:20]], "citation_count": item.get("citationCount"),
                         "tldr_model_generated": tldr, "open_access_url": (item.get("openAccessPdf") or {}).get("url"), "arxiv_id": ids.get("ArXiv")},
        })
    return results


def _pubmed(client: httpx.Client, query: str, limit: int) -> list[dict[str, Any]]:
    found = client.get(PUBMED_SEARCH_URL, params={"db": "pubmed", "term": query, "retmax": limit, "retmode": "json"})
    if found.status_code >= 400:
        raise RuntimeError(f"HTTP {found.status_code}")
    ids = (found.json().get("esearchresult") or {}).get("idlist") or []
    if not ids:
        return []
    fetched = client.get(PUBMED_FETCH_URL, params={"db": "pubmed", "id": ",".join(ids[:limit]), "retmode": "xml"})
    if fetched.status_code >= 400:
        raise RuntimeError(f"HTTP {fetched.status_code}")
    try:
        root = ET.fromstring(fetched.text)
    except ET.ParseError as exc:
        raise ValueError("PubMed returned malformed XML") from exc
    results = []
    for article in root.findall(".//PubmedArticle")[:limit]:
        pmid = _clean_text(article.findtext(".//PMID"))
        abstract = _clean_text(" ".join("".join(node.itertext()) for node in article.findall(".//Abstract/AbstractText")))
        doi = next((_clean_text(node.text) for node in article.findall(".//ArticleId") if node.attrib.get("IdType") == "doi"), None)
        pmc = next((_clean_text(node.text) for node in article.findall(".//ArticleId") if node.attrib.get("IdType") == "pmc"), None)
        oa_url = f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc}/pdf/" if pmc and pmc.upper().startswith("PMC") else None
        authors = [" ".join(filter(None, [a.findtext("ForeName"), a.findtext("LastName")])) for a in article.findall(".//Author")[:20]]
        results.append({
            "title": _clean_text("".join(article.find(".//ArticleTitle").itertext()) if article.find(".//ArticleTitle") is not None else "") or "Untitled PubMed record",
            "doi": doi, "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else None, "content": abstract,
            "read_scope": "abstract" if abstract else "metadata", "kind": "literature_metadata",
            "metadata": {"provider": "pubmed", "pmid": pmid, "pmc": pmc, "open_access_url": oa_url, "authors": authors,
                         "journal": _clean_text(article.findtext(".//Journal/Title")),
                         "published": _clean_text(article.findtext(".//PubDate/Year"))},
        })
    return results


def _title_key(title: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (title or "").lower())


def search_literature(query: str, limit: int = 5, providers: list[str] | tuple[str, ...] | None = None) -> dict[str, Any]:
    """Query selected providers, preserving partial results and raw payloads; dedupe by DOI and title."""

    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    limit = _bounded_limit(limit)
    selected = [p for p in (providers or DEFAULT_PROVIDERS) if p in PROVIDERS] or list(DEFAULT_PROVIDERS)
    sources: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    timeout = httpx.Timeout(DEFAULT_TIMEOUT, connect=5.0)
    headers = {"User-Agent": "research-agent/0.2 (local metadata search)"}
    with httpx.Client(timeout=timeout, headers=headers, follow_redirects=True) as client:
        for provider in selected:
            try:
                if provider == "crossref":
                    parsed = _crossref(client.get(CROSSREF_URL, params={"query": query, "rows": limit}), limit)
                elif provider == "arxiv":
                    parsed = _arxiv(client.get(ARXIV_URL, params={"search_query": f"all:{query}", "max_results": limit}), limit)
                elif provider == "openalex":
                    parsed = _openalex(client.get(OPENALEX_URL, params={"search": query, "per-page": limit}), limit)
                elif provider == "semantic_scholar":
                    parsed = _semantic_scholar(client.get(S2_URL, params={"query": query, "limit": limit, "fields": "title,abstract,externalIds,url,year,authors,citationCount,openAccessPdf,tldr"}), limit)
                else:
                    parsed = _pubmed(client, query, limit)
                sources.extend(parsed)
            except Exception as exc:  # keep one provider failure from erasing the others
                errors.append(_error(provider, exc))
    unique, seen = [], set()
    for item in sources:
        keys = {k for k in ((item.get("doi") or "").lower(), _title_key(item.get("title", ""))) if k}
        if keys & seen:
            continue
        seen |= keys
        unique.append(item)
    return {"sources": unique, "errors": errors, "query": query, "providers": selected}


MAX_OA_PDF_BYTES = 25 * 1024 * 1024
_REAL_HTTPX_CLIENT = httpx.Client


def _check_global_ip(address: str) -> None:
    ip = ipaddress.ip_address(address)
    if not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
        raise ValueError(f"blocked non-public address: {address}")


def _safe_public_url(url: str, *, resolve_dns: bool = True) -> str:
    candidate = str(url or "").strip()
    parts = urlsplit(candidate)
    if parts.scheme != "https" or not parts.netloc or not parts.hostname:
        raise ValueError("open-access URL must use https with a valid public host")
    if parts.username is not None or parts.password is not None:
        raise ValueError("open-access URL must not contain credentials")
    host = parts.hostname.lower().rstrip(".")
    if host in {"localhost", "ip6-localhost"} or host.endswith((".localhost", ".local", ".internal", ".lan", ".home.arpa")):
        raise ValueError(f"blocked local host: {host}")
    try:
        _check_global_ip(host)
    except ValueError as exc:
        if "blocked non-public" in str(exc):
            raise
        if resolve_dns and httpx.Client is _REAL_HTTPX_CLIENT:
            infos = socket.getaddrinfo(host, parts.port or 443, type=socket.SOCK_STREAM)
            for info in infos:
                _check_global_ip(info[4][0])
    return candidate


def resolve_open_access_url(*, doi: str | None = None, url: str | None = None, metadata: dict[str, Any] | None = None) -> str | None:
    meta = metadata or {}
    direct = str(meta.get("open_access_url") or "").strip()
    if direct.startswith("http://arxiv.org/"):
        direct = "https://" + direct[len("http://"):]
    if direct.startswith("https://"):
        return direct
    arxiv_id = str(meta.get("arxiv_id") or "").strip()
    if arxiv_id:
        return f"https://arxiv.org/pdf/{arxiv_id}.pdf"
    if url and "arxiv.org/abs/" in str(url):
        return str(url).replace("http://", "https://").replace("/abs/", "/pdf/")
    clean_doi = str(doi or "").replace("https://doi.org/", "").replace("http://doi.org/", "").strip()
    if clean_doi:
        timeout = httpx.Timeout(8.0, connect=4.0)
        headers = {"User-Agent": "research-agent/0.2 (open-access lookup)"}
        try:
            with httpx.Client(timeout=timeout, headers=headers, follow_redirects=True) as client:
                resp = client.get(f"{OPENALEX_URL}/https://doi.org/{clean_doi}")
                if resp.status_code == 200:
                    oa = (resp.json().get("open_access") or {}).get("oa_url")
                    if isinstance(oa, str) and oa.strip().startswith("https://"):
                        return oa.strip()
        except Exception:
            return None
    return None


def fetch_open_access_pdf(url: str, *, max_bytes: int = MAX_OA_PDF_BYTES, timeout: float = 20.0) -> dict[str, Any]:
    """Safely download an open-access PDF over HTTPS and parse full text without bypassing paywalls or anti-bot gates."""
    from .documents import DocumentParseError, parse_document

    current_url = _safe_public_url(url)
    headers = {"User-Agent": "research-agent/0.2 (open-access fulltext)", "Accept": "application/pdf,*/*;q=0.5"}
    http_timeout = httpx.Timeout(timeout, connect=5.0)
    with httpx.Client(timeout=http_timeout, headers=headers, follow_redirects=False) as client:
        data = b""
        content_type = ""
        for _ in range(6):
            response = client.get(current_url)
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("location")
                if not location:
                    return {"status": "unavailable", "reason": "redirect_missing_location", "url": current_url}
                current_url = _safe_public_url(urljoin(current_url, location))
                continue
            if response.status_code in {401, 403, 429}:
                return {"status": "unavailable", "reason": f"access_restricted_http_{response.status_code}", "url": current_url}
            if response.status_code >= 400:
                return {"status": "unavailable", "reason": f"http_{response.status_code}", "url": current_url}
            content_type = str(response.headers.get("content-type") or "").lower()
            raw_bytes = response.content
            if len(raw_bytes) > max_bytes:
                return {"status": "unavailable", "reason": "pdf_exceeds_size_limit", "url": current_url}
            data = raw_bytes
            break
        else:
            return {"status": "unavailable", "reason": "too_many_redirects", "url": current_url}

    if not data.startswith(b"%PDF-"):
        reason = "html_landing_or_paywall" if ("html" in content_type or b"<html" in data[:512].lower()) else "not_a_pdf"
        return {"status": "unavailable", "reason": reason, "url": current_url}
    try:
        parsed = parse_document(data, "open_access.pdf")
    except DocumentParseError as exc:
        return {"status": "unavailable", "reason": f"pdf_parse_error: {exc}", "url": current_url}
    return {
        "status": "fetched",
        "url": current_url,
        "pdf_bytes": data,
        "content": parsed["content"],
        "read_scope": parsed["read_scope"],
        "metadata": parsed["metadata"],
    }

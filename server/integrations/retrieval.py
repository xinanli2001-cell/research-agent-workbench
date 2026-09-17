"""Local chunking, BM25 retrieval and verbatim quote verification.

The evidence pipeline follows the PaperQA2 idea (Future House, Apache-2.0):
retrieve candidate chunks, let the model write query-contextual scored
summaries, and keep only evidence whose quotes can be located in the source.
This module is an independent, dependency-free implementation; no PaperQA
code is copied.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from typing import Any

CHUNK_CHARS = 1200
CHUNK_OVERLAP = 200
TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9\-]{1,}|\d+(?:\.\d+)?|[一-鿿]")
STOPWORDS = {"the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "have", "has", "not", "but", "its", "their",
             "into", "our", "can", "may", "been", "which", "these", "those", "than", "also", "such", "using", "use", "used",
             "的", "了", "和", "是", "在", "与", "及", "或", "对", "为", "中", "等", "以", "其", "并", "由"}


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = text.replace("­", "").replace("-\n", "")
    return re.sub(r"\s+", " ", text).strip().lower()


def tokens(text: str) -> list[str]:
    result = []
    for token in TOKEN.findall(normalize(text)):
        if token in STOPWORDS:
            continue
        result.append(token)
    # Chinese has no whitespace tokens; add character bigrams for better matching.
    chinese = [t for t in result if len(t) == 1 and "一" <= t <= "鿿"]
    result.extend(a + b for a, b in zip(chinese, chinese[1:]))
    return result


def chunk(text: str, size: int = CHUNK_CHARS, overlap: int = CHUNK_OVERLAP) -> list[dict[str, Any]]:
    text = text or ""
    chunks, start = [], 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            boundary = max(text.rfind("\n", start + size // 2, end), text.rfind(". ", start + size // 2, end), text.rfind("。", start + size // 2, end))
            if boundary > start:
                end = boundary + 1
        chunks.append({"offset": start, "text": text[start:end]})
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return chunks


class BM25:
    def __init__(self, documents: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.documents, self.k1, self.b = documents, k1, b
        self.lengths = [len(doc) for doc in documents]
        self.average = sum(self.lengths) / len(documents) if documents else 0
        frequency = Counter()
        for doc in documents:
            frequency.update(set(doc))
        self.idf = {term: math.log(1 + (len(documents) - n + 0.5) / (n + 0.5)) for term, n in frequency.items()}
        self.counts = [Counter(doc) for doc in documents]

    def score(self, query: list[str], index: int) -> float:
        counts, length, total = self.counts[index], self.lengths[index], 0.0
        for term in set(query):
            if term not in counts:
                continue
            tf = counts[term]
            total += self.idf.get(term, 0) * tf * (self.k1 + 1) / (tf + self.k1 * (1 - self.b + self.b * length / (self.average or 1)))
        return total


def retrieve(sources: list[dict[str, Any]], queries: list[str], *, top_k: int = 16, per_source: int = 3) -> list[dict[str, Any]]:
    """Return the best chunks across ``sources`` ({id,title,content,read_scope}) for ``queries``."""
    candidates = []
    for source in sources:
        for number, item in enumerate(chunk(source.get("content") or "")):
            candidates.append({"source_id": source["id"], "title": source.get("title"), "read_scope": source.get("read_scope"),
                               "chunk_id": f"{source['id']}#c{number}", "offset": item["offset"], "text": item["text"]})
    if not candidates:
        return []
    index = BM25([tokens(item["text"]) for item in candidates])
    query_tokens = [tokens(query) for query in queries if query and query.strip()]
    for position, item in enumerate(candidates):
        item["score"] = round(max((index.score(q, position) for q in query_tokens), default=0.0), 4)
    ranked, used = [], Counter()
    for item in sorted(candidates, key=lambda x: (-x["score"], x["chunk_id"])):
        if item["score"] <= 0 or used[item["source_id"]] >= per_source:
            continue
        used[item["source_id"]] += 1
        ranked.append(item)
        if len(ranked) >= top_k:
            break
    return ranked


def locate_quote(quote: str, content: str) -> int | None:
    """Return the character offset of ``quote`` in ``content`` after whitespace/case normalization."""
    if not quote or len(quote.strip()) < 12:
        return None
    if quote in content:
        return content.index(quote)
    target = normalize(quote)
    haystack = normalize(content)
    position = haystack.find(target)
    if position < 0:
        return None
    # Map normalized offset back approximately by proportion; the locator is advisory.
    return int(position * len(content) / max(1, len(haystack)))


def lexical_support(claim: str, content: str) -> float:
    """Share of distinctive claim terms that occur in the content (0..1). Heuristic, not semantic."""
    claim_terms = {t for t in tokens(claim) if not t.replace(".", "").isdigit()}
    if not claim_terms:
        return 0.0
    content_terms = set(tokens(content))
    return round(len(claim_terms & content_terms) / len(claim_terms), 3)

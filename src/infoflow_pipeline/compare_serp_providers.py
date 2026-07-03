from __future__ import annotations

import argparse
import csv
import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from clientdcf.client import RestClient
from infoflow_pipeline.collect_search_results import API_PATH, extract_urls as extract_dataforseo_urls


UAE_DATAFORSEO_LOCATION_CODE = 2784
UAE_SERPAPI_LOCATION = "United Arab Emirates"
UAE_SERPAPI_GL = "ae"
ENGLISH_LANGUAGE_CODE = "en"
DEFAULT_QUERY_COUNT = 25
DEFAULT_RESULT_COUNT = 20
SERPAPI_ENDPOINT = "https://serpapi.com/search"


class SerpProvider(Protocol):
    name: str

    def search_urls(self, query: str, *, limit: int = DEFAULT_RESULT_COUNT) -> list[str]:
        ...


@dataclass(frozen=True)
class QueryComparison:
    query: str
    dataforseo_count: int
    serpapi_count: int
    exact_overlap_count: int
    normalized_overlap_count: int
    dataforseo_only_count: int
    serpapi_only_count: int
    normalized_jaccard: float


@dataclass(frozen=True)
class ProviderUrls:
    query: str
    dataforseo_urls: list[str]
    serpapi_urls: list[str]


class DataForSeoOrganicProvider:
    name = "dataforseo"

    def __init__(
        self,
        *,
        login: str,
        password: str,
        api_base_url: str = "https://api.dataforseo.com",
        api_path: str = API_PATH,
        language_code: str = ENGLISH_LANGUAGE_CODE,
        location_code: int = UAE_DATAFORSEO_LOCATION_CODE,
    ) -> None:
        self.client = RestClient(login, password, api_base_url=api_base_url)
        self.api_path = api_path
        self.language_code = language_code
        self.location_code = location_code

    def search_urls(self, query: str, *, limit: int = DEFAULT_RESULT_COUNT) -> list[str]:
        post_data = {
            0: {
                "language_code": self.language_code,
                "location_code": self.location_code,
                "depth": limit,
                "keyword": query,
            }
        }
        response = self.client.post(self.api_path, post_data)
        status_code = response.get("status_code")
        if status_code != 20000:
            message = response.get("status_message") or "unknown DataForSEO error"
            raise RuntimeError(f"DataForSEO status {status_code}: {message}")
        return dedupe_preserve_order(extract_dataforseo_urls(response))[:limit]


class SerpApiGoogleProvider:
    name = "serpapi"

    def __init__(
        self,
        *,
        api_key: str,
        session: requests.Session | None = None,
        endpoint: str = SERPAPI_ENDPOINT,
        location: str = UAE_SERPAPI_LOCATION,
        gl: str = UAE_SERPAPI_GL,
        hl: str = ENGLISH_LANGUAGE_CODE,
        timeout: float = 60.0,
        page_size: int = 10,
    ) -> None:
        self.api_key = api_key
        self.session = session or requests.Session()
        self.endpoint = endpoint
        self.location = location
        self.gl = gl
        self.hl = hl
        self.timeout = timeout
        self.page_size = page_size

    def search_urls(self, query: str, *, limit: int = DEFAULT_RESULT_COUNT) -> list[str]:
        urls: list[str] = []
        for start in range(0, limit, self.page_size):
            payload = self._get_json(query, start=start)
            page_urls = extract_serpapi_urls(payload)
            if not page_urls:
                break
            urls.extend(page_urls)
            urls = dedupe_preserve_order(urls)
            if len(urls) >= limit:
                break
        return urls[:limit]

    def _get_json(self, query: str, *, start: int) -> dict[str, Any]:
        params = {
            "engine": "google",
            "q": query,
            "location": self.location,
            "gl": self.gl,
            "hl": self.hl,
            "start": start,
            "api_key": self.api_key,
            "output": "json",
        }
        response = self.session.get(self.endpoint, params=params, timeout=self.timeout)
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict) and payload.get("error"):
            raise RuntimeError(f"SerpApi error: {payload['error']}")
        if not isinstance(payload, dict):
            raise RuntimeError("SerpApi returned a non-object JSON response")
        return payload


def extract_serpapi_urls(response: dict[str, Any]) -> list[str]:
    results = response.get("organic_results") or []
    urls: list[str] = []
    for item in results:
        if isinstance(item, dict) and item.get("link"):
            urls.append(str(item["link"]))
    return urls


def load_queries(path: Path, *, limit: int = DEFAULT_QUERY_COUNT) -> list[str]:
    with path.open("r", newline="", encoding="utf-8") as handle:
        sample = handle.read(4096)
        handle.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=";,")
        except csv.Error:
            dialect = csv.excel
            dialect.delimiter = ";"
        reader = csv.DictReader(handle, dialect=dialect)
        if not reader.fieldnames:
            raise ValueError(f"Query CSV has no header row: {path}")
        query_column = _pick_query_column(reader.fieldnames)
        queries = [
            (row.get(query_column) or "").strip()
            for row in reader
            if (row.get(query_column) or "").strip()
        ]
    return queries[:limit]


def compare_url_lists(
    query: str,
    dataforseo_urls: list[str],
    serpapi_urls: list[str],
) -> QueryComparison:
    dataforseo_exact = set(dataforseo_urls)
    serpapi_exact = set(serpapi_urls)
    dataforseo_normalized = {normalize_url(url) for url in dataforseo_urls}
    serpapi_normalized = {normalize_url(url) for url in serpapi_urls}
    normalized_union = dataforseo_normalized | serpapi_normalized
    normalized_overlap = dataforseo_normalized & serpapi_normalized
    return QueryComparison(
        query=query,
        dataforseo_count=len(dataforseo_urls),
        serpapi_count=len(serpapi_urls),
        exact_overlap_count=len(dataforseo_exact & serpapi_exact),
        normalized_overlap_count=len(normalized_overlap),
        dataforseo_only_count=len(dataforseo_normalized - serpapi_normalized),
        serpapi_only_count=len(serpapi_normalized - dataforseo_normalized),
        normalized_jaccard=(len(normalized_overlap) / len(normalized_union)) if normalized_union else 1.0,
    )


def run_comparison(
    *,
    queries: Iterable[str],
    dataforseo: SerpProvider,
    serpapi: SerpProvider,
    output_dir: Path,
    result_count: int = DEFAULT_RESULT_COUNT,
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    collected: list[ProviderUrls] = []
    comparisons: list[QueryComparison] = []

    for query in queries:
        dataforseo_urls = dataforseo.search_urls(query, limit=result_count)
        serpapi_urls = serpapi.search_urls(query, limit=result_count)
        collected.append(
            ProviderUrls(query=query, dataforseo_urls=dataforseo_urls, serpapi_urls=serpapi_urls)
        )
        comparisons.append(compare_url_lists(query, dataforseo_urls, serpapi_urls))

    write_url_comparison_csv(output_dir / "serp_provider_url_comparison.csv", collected)
    summary = build_summary(comparisons, result_count=result_count)
    (output_dir / "serp_provider_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return summary


def build_summary(comparisons: list[QueryComparison], *, result_count: int) -> dict[str, Any]:
    averages = {
        "dataforseo_count": _average(item.dataforseo_count for item in comparisons),
        "serpapi_count": _average(item.serpapi_count for item in comparisons),
        "exact_overlap_count": _average(item.exact_overlap_count for item in comparisons),
        "normalized_overlap_count": _average(item.normalized_overlap_count for item in comparisons),
        "normalized_jaccard": _average(item.normalized_jaccard for item in comparisons),
    }
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "query_count": len(comparisons),
        "expected_result_count_per_provider": result_count,
        "jurisdiction": {
            "name": UAE_SERPAPI_LOCATION,
            "dataforseo_location_code": UAE_DATAFORSEO_LOCATION_CODE,
            "serpapi_gl": UAE_SERPAPI_GL,
        },
        "language_code": ENGLISH_LANGUAGE_CODE,
        "averages": averages,
        "queries": [asdict(item) for item in comparisons],
    }


def write_url_comparison_csv(path: Path, results: list[ProviderUrls]) -> None:
    fieldnames = [
        "query",
        "normalized_url",
        "dataforseo_rank",
        "dataforseo_url",
        "serpapi_rank",
        "serpapi_url",
        "presence",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, delimiter=";", lineterminator="\n")
        writer.writeheader()
        for result in results:
            for row in iter_comparison_rows(result):
                writer.writerow(row)


def iter_comparison_rows(result: ProviderUrls) -> Iterable[dict[str, str | int]]:
    dataforseo_by_normalized = _ranked_by_normalized_url(result.dataforseo_urls)
    serpapi_by_normalized = _ranked_by_normalized_url(result.serpapi_urls)
    for normalized_url in sorted(dataforseo_by_normalized | serpapi_by_normalized):
        dataforseo_rank_url = dataforseo_by_normalized.get(normalized_url)
        serpapi_rank_url = serpapi_by_normalized.get(normalized_url)
        if dataforseo_rank_url and serpapi_rank_url:
            presence = "both"
        elif dataforseo_rank_url:
            presence = "dataforseo_only"
        else:
            presence = "serpapi_only"
        yield {
            "query": result.query,
            "normalized_url": normalized_url,
            "dataforseo_rank": dataforseo_rank_url[0] if dataforseo_rank_url else "",
            "dataforseo_url": dataforseo_rank_url[1] if dataforseo_rank_url else "",
            "serpapi_rank": serpapi_rank_url[0] if serpapi_rank_url else "",
            "serpapi_url": serpapi_rank_url[1] if serpapi_rank_url else "",
            "presence": presence,
        }


def normalize_url(url: str) -> str:
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower() or "https"
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/") or "/"
    query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)), doseq=True)
    return urlunsplit((scheme, netloc, path, query, ""))


def dedupe_preserve_order(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            deduped.append(value)
    return deduped


def _pick_query_column(fieldnames: list[str]) -> str:
    normalized = {name.strip().casefold(): name for name in fieldnames}
    for candidate in ("keyword", "keywords", "query", "q"):
        if candidate in normalized:
            return normalized[candidate]
    return fieldnames[0]


def _ranked_by_normalized_url(urls: list[str]) -> dict[str, tuple[int, str]]:
    ranked: dict[str, tuple[int, str]] = {}
    for index, url in enumerate(urls, start=1):
        ranked.setdefault(normalize_url(url), (index, url))
    return ranked


def _average(values: Iterable[float]) -> float:
    materialized = list(values)
    if not materialized:
        return 0.0
    return sum(materialized) / len(materialized)


def _env_value(*names: str) -> str:
    for name in names:
        value = (os.getenv(name) or "").strip()
        if value:
            return value
    raise ValueError(f"Missing required environment variable; checked: {', '.join(names)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare DataForSEO and SerpApi organic URLs.")
    parser.add_argument("--queries", required=True, type=Path, help="CSV with 25 query rows.")
    parser.add_argument("--out", required=True, type=Path, help="Directory for comparison artifacts.")
    parser.add_argument("--query-count", type=int, default=DEFAULT_QUERY_COUNT)
    parser.add_argument("--result-count", type=int, default=DEFAULT_RESULT_COUNT)
    args = parser.parse_args(argv)

    queries = load_queries(args.queries, limit=args.query_count)
    if len(queries) != args.query_count:
        raise ValueError(f"Expected {args.query_count} queries, found {len(queries)} in {args.queries}")

    dataforseo = DataForSeoOrganicProvider(
        login=_env_value("SEO_USER", "DATAFORSEO_LOGIN"),
        password=_env_value("SEO_PASS", "DATAFORSEO_PASSWORD"),
    )
    serpapi = SerpApiGoogleProvider(api_key=_env_value("SERPAPI_KEY"))
    summary = run_comparison(
        queries=queries,
        dataforseo=dataforseo,
        serpapi=serpapi,
        output_dir=args.out,
        result_count=args.result_count,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

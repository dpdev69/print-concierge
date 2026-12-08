from __future__ import annotations

from typing import Any, Mapping, Sequence

from print_concierge.http import HttpStatusError, PooledHttpClient
from print_concierge.search.base import ModelSearchResult, SearchProvider

PRINTABLES_GRAPHQL_URL = "https://api.printables.com/graphql/"

_SEARCH_MODELS_QUERY = """
query SearchModels($query: String!, $limit: Int!) {
  result: searchPrints2(query: $query, limit: $limit, printType: print) {
    items {
      id
      name
      slug
      ratingAvg
      likesCount
      downloadCount
      user { publicUsername }
      license { abbreviation }
    }
  }
}
""".strip()

_FETCH_MODEL_FILES_QUERY = """
query FetchModelFiles($id: ID!) {
  print(id: $id) {
    id
    name
    slug
    license { abbreviation }
    stls { id name fileSize }
    gcodes {
      id
      name
      fileSize
      printDuration
      weight
      material { name }
      printer { name }
    }
  }
}
""".strip()


class PrintablesGraphQLProvider(SearchProvider):
    provider_name = "printables"

    def __init__(
        self,
        *,
        endpoint_url: str = PRINTABLES_GRAPHQL_URL,
        http_client: PooledHttpClient | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._endpoint_url = endpoint_url
        self._timeout = float(timeout)
        self._owns_client = http_client is None
        self._client = http_client or PooledHttpClient(timeout=self._timeout)

    def __enter__(self) -> "PrintablesGraphQLProvider":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def search(self, query: str, **kwargs: Any) -> Sequence[ModelSearchResult]:
        limit = int(kwargs.get("limit") or 5)
        data = self._graphql(
            _SEARCH_MODELS_QUERY,
            {"query": str(query), "limit": limit},
        )
        result_block = data.get("result") if isinstance(data, Mapping) else None
        raw_items = result_block.get("items") if isinstance(result_block, Mapping) else None
        if not isinstance(raw_items, list):
            return ()

        results: list[ModelSearchResult] = []
        for item in raw_items:
            if not isinstance(item, Mapping):
                continue
            item_id = item.get("id")
            if item_id is None or str(item_id).strip() == "":
                continue
            item_id_str = str(item_id).strip()
            title = str(item.get("name") or "Untitled model")
            slug = str(item.get("slug") or "").strip()

            user = item.get("user") if isinstance(item.get("user"), Mapping) else {}
            author_raw = user.get("publicUsername")
            author = str(author_raw).strip() if author_raw else None

            license_obj = item.get("license") if isinstance(item.get("license"), Mapping) else {}
            license_raw = license_obj.get("abbreviation")
            license_abbr = str(license_raw).strip() if license_raw else None

            rating_float = _float_or_none(item.get("ratingAvg"))
            likes_int = _int_or_none(item.get("likesCount"))
            downloads_int = _int_or_none(item.get("downloadCount"))

            desc_parts: list[str] = []
            if author:
                desc_parts.append(f"By {author}")
            if rating_float is not None and rating_float > 0:
                desc_parts.append(f"★{rating_float:.1f}")
            if downloads_int is not None:
                desc_parts.append(f"{downloads_int} downloads")
            description = " · ".join(desc_parts)

            if slug:
                source = f"https://www.printables.com/model/{item_id_str}-{slug}"
            else:
                source = f"https://www.printables.com/model/{item_id_str}"

            warnings: tuple[str, ...] = (
                ("missing_file_hash",)
                if license_abbr
                else ("missing_file_hash", "missing_license")
            )

            results.append(
                ModelSearchResult(
                    provider="printables",
                    result_id=f"printables:{item_id_str}",
                    model_id=item_id_str,
                    title=title,
                    description=description,
                    license=license_abbr,
                    source=source,
                    warnings=warnings,
                    metadata={
                        "origin_site": "printables",
                        "author": author,
                        "rating": rating_float,
                        "likes": likes_int,
                        "downloads": downloads_int,
                        "discovery_only": True,
                    },
                )
            )
            if len(results) >= limit:
                break
        return tuple(results)

    def fetch_model_files(self, model_id: str) -> dict[str, Any]:
        model_id_str = str(model_id).strip()
        if not model_id_str:
            raise ValueError("model_id is required")
        data = self._graphql(_FETCH_MODEL_FILES_QUERY, {"id": model_id_str})
        print_obj = data.get("print") if isinstance(data, Mapping) else None
        if not isinstance(print_obj, Mapping):
            raise LookupError(f"Printables model not found: {model_id_str}")

        license_obj = (
            print_obj.get("license")
            if isinstance(print_obj.get("license"), Mapping)
            else None
        )
        raw_stls = print_obj.get("stls")
        stls: list[dict[str, Any]] = []
        if isinstance(raw_stls, list):
            for entry in raw_stls:
                if isinstance(entry, Mapping):
                    stls.append(dict(entry))

        raw_gcodes = print_obj.get("gcodes")
        gcodes: list[dict[str, Any]] = []
        if isinstance(raw_gcodes, list):
            for entry in raw_gcodes:
                if not isinstance(entry, Mapping):
                    continue
                gcode_item = dict(entry)
                printer = entry.get("printer")
                printer_name = (
                    str(printer.get("name") or "").strip()
                    if isinstance(printer, Mapping)
                    else ""
                )
                if printer_name and "bambu" not in printer_name.casefold():
                    existing = list(gcode_item.get("warnings") or [])
                    if "non_bambu_gcode_printer" not in existing:
                        existing.append("non_bambu_gcode_printer")
                    gcode_item["warnings"] = existing
                gcodes.append(gcode_item)

        resolved_id = str(print_obj.get("id") or model_id_str)
        slug = str(print_obj.get("slug") or "").strip()
        model_url = (
            f"https://www.printables.com/model/{resolved_id}-{slug}"
            if slug
            else f"https://www.printables.com/model/{resolved_id}"
        )

        return {
            "id": resolved_id,
            "name": print_obj.get("name"),
            "slug": print_obj.get("slug"),
            "url": model_url,
            "license": dict(license_obj) if license_obj is not None else None,
            "stls": stls,
            "gcodes": gcodes,
        }

    def _graphql(self, query: str, variables: Mapping[str, Any]) -> Mapping[str, Any]:
        resp = self._client.post(
            self._endpoint_url,
            json_body={"query": query, "variables": dict(variables)},
            headers={"Accept": "application/json"},
            timeout=self._timeout,
        )
        if resp.status >= 400:
            raise HttpStatusError(
                f"Printables GraphQL returned HTTP {resp.status}",
                status=resp.status,
                url=self._endpoint_url,
                body=resp.body[:4096],
            )
        payload = resp.json()
        if not isinstance(payload, Mapping):
            raise ValueError("Printables GraphQL returned a non-object JSON payload")
        errors = payload.get("errors")
        data = payload.get("data")
        has_data = isinstance(data, Mapping) and any(
            value is not None for value in data.values()
        )
        if errors and not has_data:
            raise ValueError(f"Printables GraphQL error: {_format_graphql_errors(errors)}")
        return data if isinstance(data, Mapping) else {}


def _format_graphql_errors(errors: Any) -> str:
    if isinstance(errors, list):
        messages = []
        for item in errors:
            if isinstance(item, Mapping) and item.get("message"):
                messages.append(str(item["message"]))
            else:
                messages.append(str(item))
        if messages:
            return "; ".join(messages)[:300]
    return str(errors)[:300]


def _float_or_none(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int_or_none(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterable, Sequence

from print_concierge.audit import redact_secrets
from print_concierge.search.base import ModelSearchResult, SearchProvider, SearchReport


class CompositeSearchProvider(SearchProvider):
    provider_name = "composite"

    def __init__(self, providers: Iterable[SearchProvider], *, ignore_errors: bool = True):
        self._providers = tuple(providers)
        self._ignore_errors = ignore_errors

    def __enter__(self) -> "CompositeSearchProvider":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        for provider in self._providers:
            closer = getattr(provider, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    pass

    def search_with_report(self, query: str, **kwargs: Any) -> SearchReport:
        limit = kwargs.get("limit")
        limit_int = int(limit) if limit is not None else None
        if not self._providers:
            return SearchReport(results=(), provider_errors=())

        def _query_one(
            provider: SearchProvider,
        ) -> tuple[SearchProvider, list[ModelSearchResult] | None, BaseException | None]:
            try:
                return provider, list(provider.search(query, **kwargs)), None
            except Exception as exc:
                return provider, None, exc

        if len(self._providers) > 1:
            max_workers = min(8, len(self._providers))
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = [executor.submit(_query_one, provider) for provider in self._providers]
                outcomes = [future.result() for future in futures]
        else:
            outcomes = [_query_one(self._providers[0])]

        seen: set[tuple[str, str]] = set()
        results: list[ModelSearchResult] = []
        provider_errors: list[dict[str, str]] = []

        for provider, provider_results, exc in outcomes:
            if exc is not None:
                if not self._ignore_errors:
                    raise exc
                provider_label = str(
                    getattr(provider, "provider_name", provider.__class__.__name__)
                )
                redacted_error = str(
                    redact_secrets(f"{exc.__class__.__name__}: {exc}")
                )[:300]
                provider_errors.append(
                    {"provider": provider_label, "error": redacted_error}
                )
                continue
            for result in provider_results or ():
                if limit_int is not None and len(results) >= limit_int:
                    break
                key = (result.provider, result.result_id)
                if key in seen:
                    continue
                seen.add(key)
                results.append(result)

        return SearchReport(
            results=tuple(results),
            provider_errors=tuple(provider_errors),
        )

    def search(self, query: str, **kwargs: Any) -> Sequence[ModelSearchResult]:
        return self.search_with_report(query, **kwargs).results

from __future__ import annotations

import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Sequence

from print_concierge.audit import REDACTED
from print_concierge.search import (
    CompositeSearchProvider,
    LocalArchiveSearchProvider,
    ModelSearchResult,
    PrintablesGraphQLProvider,
    PublicModelSiteSearchProvider,
    SearchProvider,
    ThreeDSearchProvider,
    default_public_search_provider,
)


class _PrintablesMockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: "_PrintablesMockServer"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length > 0 else b"{}"
        req = json.loads(body.decode("utf-8"))
        self.server.received.append(req)
        query = req.get("query", "")

        if "searchPrints2" in query:
            payload = {
                "data": {
                    "result": {
                        "items": [
                            {
                                "id": "12345",
                                "name": "Gridfinity Desk Tray",
                                "slug": "gridfinity-desk-tray",
                                "ratingAvg": 4.85,
                                "likesCount": 420,
                                "downloadCount": 1950,
                                "user": {"publicUsername": "maker_jane"},
                                "license": {"abbreviation": "CC BY 4.0"},
                            },
                            {
                                "id": "67890",
                                "name": "Cable Clip Unlicensed",
                                "slug": "",
                                "ratingAvg": None,
                                "likesCount": 12,
                                "downloadCount": 88,
                                "user": {},
                                "license": None,
                            },
                        ]
                    }
                }
            }
        elif "FetchModelFiles" in query:
            payload = {
                "data": {
                    "print": {
                        "id": "12345",
                        "name": "Gridfinity Desk Tray",
                        "slug": "gridfinity-desk-tray",
                        "license": {"abbreviation": "CC BY 4.0"},
                        "stls": [
                            {"id": "s1", "name": "tray.stl", "fileSize": 50000},
                        ],
                        "gcodes": [
                            {
                                "id": "g1",
                                "name": "tray_mini.gcode",
                                "fileSize": 120000,
                                "printDuration": 3600,
                                "weight": 24.5,
                                "material": {"name": "PLA"},
                                "printer": {"name": "Prusa MINI & MINI+"},
                            },
                            {
                                "id": "g2",
                                "name": "tray_a1.gcode.3mf",
                                "fileSize": 135000,
                                "printDuration": 2400,
                                "weight": 22.0,
                                "material": {"name": "PLA"},
                                "printer": {"name": "Bambu Lab A1 mini"},
                            },
                        ],
                    }
                }
            }
        else:
            payload = {"errors": [{"message": "Unknown operation"}]}

        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


class _PrintablesMockServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int]) -> None:
        self.received: list[dict[str, Any]] = []
        super().__init__(server_address, _PrintablesMockHandler)


class _BarrierProvider(SearchProvider):
    def __init__(
        self,
        name: str,
        items: Sequence[ModelSearchResult],
        barrier: threading.Barrier,
        thread_ids: list[int],
        delay_seconds: float = 0.0,
    ) -> None:
        self.provider_name = name
        self._items = tuple(items)
        self._barrier = barrier
        self._thread_ids = thread_ids
        self._delay_seconds = delay_seconds

    def search(self, query: str, **kwargs: Any) -> Sequence[ModelSearchResult]:
        self._thread_ids.append(threading.get_ident())
        self._barrier.wait(timeout=2.0)
        if self._delay_seconds > 0:
            time.sleep(self._delay_seconds)
        return self._items


class _FailingProvider(SearchProvider):
    provider_name = "broken_remote"

    def search(self, query: str, **kwargs: Any) -> Sequence[ModelSearchResult]:
        raise RuntimeError(
            "upstream auth failed with Bearer super-secret-jwt and sk-live_999999"
        )


class SearchTests(unittest.TestCase):
    def test_local_archive_provider_multi_token_empty_metadata_and_select(self) -> None:
        archives = [
            {
                "archive_id": "101",
                "model_id": "m-holder",
                "title": "Headphone and Cable Holder",
                "description": "Under-desk clamp",
                "license": "CC0-1.0",
                "profile": "0.20mm Standard",
                "file_name": "holder.gcode.3mf",
                "file_type": "gcode.3mf",
                "file_hash": "sha256:aaa",
                "estimated_minutes": 42,
                "estimated_grams": 18.5,
            },
            {
                "archive_id": "102",
                "model_id": "m-benchy",
                "title": "3DBenchy Calibration Boat",
                "description": "Standard calibration boat",
                "file_name": "benchy.gcode.3mf",
                "file_type": "gcode.3mf",
                "file_hash": "sha256:bbb",
                "estimated_minutes": 30,
                "estimated_grams": 12.0,
            },
        ]
        provider = LocalArchiveSearchProvider(archives)

        # Out-of-order multi-token query matches.
        matched = provider.search("holder headphone clamp")
        self.assertEqual(len(matched), 1)
        item = matched[0]
        self.assertEqual(item.archive_id, "101")
        self.assertEqual(item.metadata["estimated_minutes"], 42)
        self.assertEqual(item.metadata["estimated_grams"], 18.5)
        self.assertEqual(item.metadata["file_type"], "gcode.3mf")
        self.assertEqual(item.source, "bambuddy://archives/101")

        # Empty query returns all items.
        all_items = provider.search("")
        self.assertEqual(len(all_items), 2)
        self.assertEqual(len(provider.search("", limit=1)), 1)

        # select() by archive_id and optional model_id.
        selected = provider.select("101", "m-holder")
        self.assertEqual(selected.title, "Headphone and Cable Holder")
        with self.assertRaises(LookupError):
            provider.select("101", "wrong-model")
        with self.assertRaises(LookupError):
            provider.select("999")

    def test_printables_graphql_provider_search_and_fetch_model_files(self) -> None:
        server = _PrintablesMockServer(("127.0.0.1", 0))
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(timeout=2.0)))

        endpoint = f"http://127.0.0.1:{server.server_address[1]}/graphql/"
        with PrintablesGraphQLProvider(endpoint_url=endpoint) as provider:
            results = provider.search("gridfinity", limit=5)
            self.assertEqual(len(results), 2)

            first = results[0]
            self.assertEqual(first.provider, "printables")
            self.assertEqual(first.result_id, "printables:12345")
            self.assertEqual(first.model_id, "12345")
            self.assertEqual(first.title, "Gridfinity Desk Tray")
            self.assertEqual(first.license, "CC BY 4.0")
            self.assertEqual(
                first.source,
                "https://www.printables.com/model/12345-gridfinity-desk-tray",
            )
            self.assertEqual(first.warnings, ("missing_file_hash",))
            self.assertEqual(first.metadata["author"], "maker_jane")
            self.assertEqual(first.metadata["rating"], 4.85)
            self.assertEqual(first.metadata["likes"], 420)
            self.assertEqual(first.metadata["downloads"], 1950)
            self.assertTrue(first.metadata["discovery_only"])
            self.assertIn("maker_jane", first.description)

            second = results[1]
            self.assertEqual(second.source, "https://www.printables.com/model/67890")
            self.assertEqual(second.warnings, ("missing_file_hash", "missing_license"))

            files = provider.fetch_model_files("12345")
            self.assertEqual(files["id"], "12345")
            self.assertEqual(len(files["stls"]), 1)
            self.assertEqual(len(files["gcodes"]), 2)

            prusa_gcode = files["gcodes"][0]
            bambu_gcode = files["gcodes"][1]
            self.assertIn("non_bambu_gcode_printer", prusa_gcode.get("warnings", []))
            self.assertNotIn("non_bambu_gcode_printer", bambu_gcode.get("warnings", []))

    def test_default_public_search_provider_selection_and_env_flags(self) -> None:
        default_provider = default_public_search_provider({})
        self.assertIsInstance(default_provider, PrintablesGraphQLProvider)
        assert default_provider is not None
        default_provider.close()

        disabled = default_public_search_provider(
            {"PRINT_CONCIERGE_PUBLIC_WEB_SEARCH_ENABLED": "false"}
        )
        self.assertIsNone(disabled)

        td = default_public_search_provider(
            {"PRINT_CONCIERGE_PUBLIC_WEB_SEARCH_BACKEND": "3dsearch"}
        )
        self.assertIsInstance(td, ThreeDSearchProvider)
        assert td is not None
        td.close()

        site = default_public_search_provider(
            {"PRINT_CONCIERGE_PUBLIC_WEB_SEARCH_BACKEND": "site-search"}
        )
        self.assertIsInstance(site, PublicModelSiteSearchProvider)
        assert site is not None
        site.close()

    def test_composite_provider_concurrent_priority_dedup_limit_and_error_report(self) -> None:
        item_a1 = ModelSearchResult(
            provider="local_archive", result_id="dup-1", title="First Copy"
        )
        item_a2 = ModelSearchResult(
            provider="local_archive", result_id="a-2", title="Archive Two"
        )
        item_dup = ModelSearchResult(
            provider="local_archive", result_id="dup-1", title="Duplicate Copy"
        )
        item_b1 = ModelSearchResult(
            provider="printables", result_id="p-1", title="Printables Hit"
        )

        barrier = threading.Barrier(2)
        thread_ids: list[int] = []
        p1 = _BarrierProvider("p1", [item_a1, item_a2], barrier, thread_ids, delay_seconds=0.08)
        p2 = _BarrierProvider("p2", [item_dup, item_b1], barrier, thread_ids, delay_seconds=0.08)
        failing = _FailingProvider()

        composite = CompositeSearchProvider([p1, failing, p2], ignore_errors=True)
        started = time.monotonic()
        report = composite.search_with_report("benchy", limit=3)
        elapsed = time.monotonic() - started

        # Barrier proves true simultaneous execution across two threads.
        self.assertEqual(len(set(thread_ids)), 2)
        self.assertLess(elapsed, 0.16, "Two 80ms providers should run concurrently")

        # Deterministic priority order preserved & duplicates removed.
        self.assertEqual(
            [(r.provider, r.result_id) for r in report.results],
            [
                ("local_archive", "dup-1"),
                ("local_archive", "a-2"),
                ("printables", "p-1"),
            ],
        )
        self.assertEqual(report.results[0].title, "First Copy")

        # Error captured and redacted rather than swallowed silently.
        self.assertEqual(len(report.provider_errors), 1)
        err = report.provider_errors[0]
        self.assertEqual(err["provider"], "broken_remote")
        self.assertNotIn("super-secret-jwt", err["error"])
        self.assertNotIn("sk-live_999999", err["error"])
        self.assertIn(REDACTED, err["error"])

        # Limit truncation works cleanly.
        barrier2 = threading.Barrier(2)
        p1_lim = _BarrierProvider("p1", [item_a1, item_a2], barrier2, [])
        p2_lim = _BarrierProvider("p2", [item_b1], barrier2, [])
        limited = CompositeSearchProvider([p1_lim, p2_lim]).search("benchy", limit=2)
        self.assertEqual(len(limited), 2)

        # ignore_errors=False propagates provider exception.
        strict = CompositeSearchProvider([failing], ignore_errors=False)
        with self.assertRaises(RuntimeError):
            strict.search_with_report("benchy")


if __name__ == "__main__":
    unittest.main()

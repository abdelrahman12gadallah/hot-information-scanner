import json
import unittest
from datetime import date
from threading import Event
from unittest.mock import patch

import app
from scan_jobs import ScanJobs
from scanner import posts_published_on


class ScanFeaturesTests(unittest.TestCase):
    def test_archive_accepts_only_the_exact_day_and_skips_auctions(self):
        def post(title, body, day, slug):
            return {"title": {"rendered": title}, "excerpt": {"rendered": body},
                    "date": day, "link": f"https://hotinformation.news/{slug}/"}

        data = [post("Public tender", "مناقصة عامة للتوريد", "2026-12-09T23:59:59", "tender"),
                post("Practice", "ممارسة محدودة للتوريد", "2026-12-09T00:00:00", "practice"),
                post("Auction", "مزايدة علنية", "2026-12-09T15:00:00", "auction"),
                post("Next day", "مناقصة عامة", "2026-12-10T00:00:00", "next")]
        with patch("scanner.read_source", return_value=(json.dumps(data).encode(), "", "application/json", {"X-WP-TotalPages": "1"})):
            listings, pages = posts_published_on(None, date(2026, 12, 9))
        self.assertEqual(pages, 1)
        self.assertEqual([item.scope for item in listings.values()], ["tender", "practice"])
        self.assertTrue(all(item.published_at.startswith("2026-12-09T") for item in listings.values()))

    def test_stop_is_idempotent_and_preserves_completed_results(self):
        entered, released, closed = Event(), Event(), Event()
        self.addCleanup(released.set)

        def fixture(*args, cancelled=None, **kwargs):
            try:
                yield {"type": "start", "can_stop": True}
                yield {"type": "result", "result": {"text": "Already read"}}
                entered.set()
                released.wait(3)
                self.assertTrue(cancelled.is_set())
                yield {"type": "result", "result": {"text": "Late result"}}
            finally:
                closed.set()

        client = app.app.test_client()
        path = "/api/scan-jobs/" + "a" * 32
        with patch("app.scan_jobs", ScanJobs()), patch("app.scan", side_effect=fixture):
            response = client.post(path, json={"provider": "gemini", "api_key": "fixture", "mode": "raw",
                                              "publication_date": "2026-12-09"})
            self.assertEqual(response.status_code, 202)
            self.assertTrue(entered.wait(2))
            for _ in range(2):
                self.assertTrue(client.delete(path).json["accepted"])
            previous = client.get(path).json
            self.assertTrue(previous["done"])
            self.assertEqual([event["type"] for event in previous["events"]], ["start", "result", "stopped"])
            released.set()
            self.assertTrue(closed.wait(2))
            self.assertEqual(client.get(path).json, previous)

    def test_legacy_scan_keeps_streaming(self):
        client = app.app.test_client()
        with patch("app.scan", return_value=(event for event in ({"type": "start"}, {"type": "done"}))) as scan:
            response = client.post("/api/scan", json={"provider": "gemini", "api_key": "fixture", "mode": "raw",
                                                     "start_page": 2, "page_count": 1})
            self.assertEqual(response.status_code, 200)
            self.assertEqual([json.loads(line)["type"] for line in response.data.splitlines()], ["start", "done"])
            self.assertEqual(scan.call_args.args[1:3], (2, 1))


if __name__ == "__main__":
    unittest.main()

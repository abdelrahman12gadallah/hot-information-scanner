import io
import json
import unittest
from datetime import date
from threading import Event
from unittest.mock import patch

from openpyxl import load_workbook

import app
from ocr import extract_opportunities
from scan_jobs import ScanJobs
from scanner import TemporarySourceError, article_images, posts_published_on, read_source, scan
from tender_import import IMPORT_COLUMNS


class ScanFeaturesTests(unittest.TestCase):
    def test_archive_keeps_auction_headlines_and_filters_only_by_date(self):
        def post(title, body, day, slug):
            return {"title": {"rendered": title}, "excerpt": {"rendered": body},
                    "date": day, "link": f"https://hotinformation.news/{slug}/"}

        data = [post("Public tender", "مناقصة عامة للتوريد", "2026-12-09T23:59:59", "tender"),
                post("Practice", "ممارسة محدودة للتوريد", "2026-12-09T00:00:00", "practice"),
                post("Auction", "مزايدة علنية", "2026-12-09T15:00:00", "auction"),
                post("Next day", "مناقصة عامة", "2026-12-10T00:00:00", "next")]
        responses = [(json.dumps(page).encode(), "", "application/json", {"X-WP-TotalPages": "2"})
                     for page in (data[:2], data[2:])]
        with patch("scanner.read_source", side_effect=responses), patch("scanner.scan_wait"):
            listings, pages = posts_published_on(None, date(2026, 12, 9))
        self.assertEqual(pages, 2)
        self.assertEqual([item.scope for item in listings.values()], ["tender", "practice", "mixed"])
        self.assertTrue(all(item.published_at.startswith("2026-12-09T") for item in listings.values()))

    def test_scan_reads_all_images_under_auction_headline(self):
        day = date(2026, 12, 9)
        site = "https://hotinformation.news"
        article = f"{site}/auction/"
        paths = [f"/wp-content/uploads/{name}.jpg" for name in ("mixed", "auction", "unreadable", "final")]
        images = "".join(f'<img data-lazy-src="{path}">' for path in paths)
        html = f'<main><article class="type-post"><h1>مزايدة علنية</h1><div class="entry-content">{images}</div></article></main>'
        archive = [{"date": day.isoformat(), "link": article, "title": {"rendered": "مزايدة علنية"},
                    "excerpt": {"rendered": "بيع بالمزاد"}}]

        def get_source(_session, url, _limit, kind):
            if kind == "json":
                return json.dumps(archive).encode(), url, "application/json", {"X-WP-TotalPages": "1"}
            if kind == "html":
                self.assertEqual(url, article)
                return html.encode(), url, "text/html", {}
            return url.encode(), url, "image/jpeg", {}

        def operation(kind, english, arabic):
            sector = "Maintenance & Facility Services" if kind == "practice" else "General Goods & Supplies"
            return {"opportunity_type": kind, "Tender Title(required)": english, "Title (Arabic)": arabic,
                    "Eligible Applicant Category": "Company",
                    "applicant_evidence": [{"category": "Company", "basis": "commercial_scope",
                                            "quote": "maintenance" if kind == "practice" else "supplies"}],
                    "Sectors": [sector],
                    "sector_evidence": [{"sector": sector, "quote": "maintenance" if kind == "practice" else "supplies"}],
                    "export_description_fields": [{"label": "النوع", "value": arabic, "value_en": english},
                                                  {"label": "الإطار القانوني", "value": "لائحة المناقصات والمزايدات",
                                                   "value_en": "Tenders and Auctions Regulations"}]}

        def provider(status, *operations):
            return json.dumps({"image_status": status, "entity_name": "", "opportunities": operations})

        tender = operation("tender", "Public Tender — supplies", "مناقصة عامة للتوريد")
        practice = operation("practice", "Public Practice — maintenance", "ممارسة عامة للصيانة")
        auction = operation("auction", "Public Auction — sale", "مزايدة علنية للبيع")
        replies = [provider("readable", tender, auction, practice), provider("readable", auction),
                   provider("needs_review"), provider("needs_review"), provider("readable", practice)]
        with (patch("scanner.read_source", side_effect=get_source) as source, patch("scanner.scan_wait"),
              patch("ocr.gemini_opportunities_text", side_effect=replies) as ocr, patch("ocr.sleep")):
            events = list(scan("fixture", 1, 1, "gemini", "structured", publication_date=day))
        self.assertEqual(ocr.call_count, 5)
        self.assertEqual([call.args[1] for call in source.call_args_list if call.args[-1] == "image"],
                         [site + path for path in paths])
        results = [event["result"] for event in events if event["type"] == "result"]
        self.assertEqual([result["status"] for result in results], ["ok", "no_opportunities", "error", "ok"])
        self.assertIn("غير مقروء", results[2]["error"])
        self.assertEqual(results[2]["image_url"], site + paths[2])
        self.assertEqual(events[-1]["type"], "done")
        rows = [item["import_row"] for result in results for item in result.get("opportunities", [])]
        self.assertEqual([row["Tender Title(required)"] for row in rows],
                         ["Public Tender — supplies", "Public Practice — maintenance", "Public Practice — maintenance"])
        self.assertTrue(all(tuple(row) == IMPORT_COLUMNS for row in rows))
        exported = app.app.test_client().post("/results.json", data={"report": json.dumps(rows)})
        self.assertEqual(exported.status_code, 200)
        self.assertEqual(len(exported.get_json()), 3)
        excel = app.app.test_client().post("/results.xlsx", data={"report": json.dumps(rows)})
        self.assertEqual(excel.status_code, 200)
        with io.BytesIO(excel.data) as stream:
            workbook = load_workbook(stream, read_only=True)
            header, *data = workbook.active.values
            workbook.close()
            self.assertEqual(header, IMPORT_COLUMNS)
            self.assertEqual([record[0] for record in data], [row[IMPORT_COLUMNS[0]] for row in exported.get_json()])

    def test_article_downloads_linked_originals_and_handles_unusable_lazy_links(self):
        site = "https://hotinformation.news"
        html = """<main><article class="type-post"><div class="entry-content">
          <a href="/wp-content/uploads/original.jpg"><img src="/wp-content/uploads/original-150x150.jpg"></a>
          <img data-lazy-src="https://other.example/photo.jpg" src="/wp-content/uploads/second.jpg">
          <a href="/wp-content/uploads/attachment.png">صورة الإعلان</a>
        </div></article></main>"""
        with patch("scanner.get_source", return_value=(html.encode(), site, "text/html")):
            images, _, _ = article_images(None, site, "mixed")
        self.assertEqual(images, [f"{site}/wp-content/uploads/{name}" for name in
                                  ("original.jpg", "second.jpg", "attachment.png")])

    def test_retry_clears_unreadable_notice_when_the_same_operation_is_fully_read(self):
        operation = {"opportunity_type": "tender", "Tender Title(required)": "Public Tender — supplies",
                     "Title (Arabic)": "مناقصة عامة للتوريد", "Eligible Applicant Category": "Company",
                     "applicant_evidence": [{"category": "Company", "basis": "commercial_scope", "quote": "supplies"}],
                     "Sectors": ["General Goods & Supplies"],
                     "sector_evidence": [{"sector": "General Goods & Supplies", "quote": "supplies"}],
                     "export_description_fields": [
                         {"label": "النوع", "value": "مناقصة عامة", "value_en": "Public Tender"},
                     ]}
        replies = [json.dumps({"image_status": status, "entity_name": "", "opportunities": [operation]})
                   for status in ("needs_review", "readable")]
        with patch("ocr.gemini_opportunities_text", side_effect=replies) as model, patch("ocr.sleep"):
            result = extract_opportunities(None, "fixture", b"image", "image/jpeg")
        self.assertEqual(model.call_count, 2)
        self.assertEqual(result["issues"], [])
        self.assertEqual(len(result["opportunities"]), 1)

    def test_temporary_image_failure_retries_before_succeeding(self):
        expected = (b"image", "https://hotinformation.news/wp-content/uploads/image.jpg", "image/jpeg", {})
        with (patch("scanner.read_source_once", side_effect=[TemporarySourceError("503"), expected]) as attempt,
              patch("scanner.scan_wait") as pause):
            self.assertEqual(read_source(None, expected[1], 100, "image"), expected)
        self.assertEqual(attempt.call_count, 2)
        pause.assert_called_once_with(1, None)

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

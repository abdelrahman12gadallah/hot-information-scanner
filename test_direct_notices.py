import io
import json
import unittest
from unittest.mock import patch

import pymupdf
from openpyxl import load_workbook

from app import app
from tender_import import IMPORT_COLUMNS, normalize_import_row


class DirectNoticeTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def events(self, response):
        self.assertEqual(response.status_code, 200)
        return [json.loads(line) for line in response.data.splitlines() if line]

    def test_direct_link_reads_only_that_notice_and_preserves_source_date(self):
        url = "https://hotinformation.news/notice/"
        image = "https://hotinformation.news/wp-content/uploads/notice.jpg"
        with (patch("scanner.posts_published_on") as archive,
              patch("scanner.read_article", return_value=([image], "2026-12-09 08:00:00", "tender", "عنوان الإعلان")) as article,
              patch("scanner.get_source", return_value=(b"image", image, "image/jpeg")) as download,
              patch("scanner.recognize", return_value="مناقصة عامة لتوريد المعدات")):
            events = self.events(self.client.post("/api/scan", json={"api_key": "fixture", "direct_url": url}))
        archive.assert_not_called()
        self.assertEqual(article.call_args.args[1], url)
        self.assertEqual(download.call_args.args[1], image)
        self.assertEqual(events[0]["direct_url"], url)
        result, = [event["result"] for event in events if event["type"] == "result"]
        self.assertEqual(result["article_url"], url)
        self.assertEqual(result["title"], "عنوان الإعلان")
        self.assertEqual(result["published_at"], "2026-12-09T08:00:00+02:00")

    def test_direct_link_rejects_category_page_and_foreign_site(self):
        html = b'<html><body class="archive"><main><article class="type-post"></article></main></body></html>'
        with patch("scanner.get_source", return_value=(html, "https://hotinformation.news/category/", "text/html")):
            events = self.events(self.client.post("/api/scan", json={"api_key": "fixture",
                                                                    "direct_url": "https://hotinformation.news/category/"}))
        self.assertIn("مش صفحة إعلان واحدة", events[-2]["result"]["error"])
        with patch("app.scan") as scan:
            response = self.client.post("/api/scan", json={"api_key": "fixture", "direct_url": "https://other.example/post"})
        self.assertEqual(response.status_code, 400)
        scan.assert_not_called()

    def test_uploaded_image_exports_without_inventing_an_article_url_or_publication_date(self):
        row = normalize_import_row({"Tender Title(required)": "Public Tender — supplies",
                                    "Sectors": "General Goods & Supplies", "Eligible Applicant Category": "Company"})
        extraction = {"opportunities": [{"import_row": row}], "ocr_model": "fixture", "issues": []}
        with (patch("scanner.posts_published_on") as archive, patch("scanner.get_source") as source,
              patch("scanner.extract_opportunities", return_value=extraction)):
            events = self.events(self.client.post("/api/scan", data={
                "settings": json.dumps({"api_key": "fixture", "provider": "gemini", "mode": "structured"}),
                "notice_file": (io.BytesIO(b"\xff\xd8\xffimage"), "إعلان.jpg"),
            }))
        archive.assert_not_called()
        source.assert_not_called()
        result, = [event["result"] for event in events if event["type"] == "result"]
        self.assertIsNone(result["published_at"])
        self.assertIsNone(result["article_url"])
        record = result["opportunities"][0]["import_row"]
        self.assertEqual(record["Source File (invisible)"], "إعلان.jpg")
        self.assertEqual(record["Aggregator Link (invisible)"], "")
        data = {"report": json.dumps([record])}
        self.assertEqual(tuple(self.client.post("/results.json", data=data).get_json()[0]), IMPORT_COLUMNS)
        excel = self.client.post("/results.xlsx", data=data)
        with io.BytesIO(excel.data) as stream:
            workbook = load_workbook(stream, read_only=True)
            self.assertEqual(next(workbook.active.values), IMPORT_COLUMNS)
            workbook.close()

    def test_uploaded_pdf_processes_every_page_as_part_of_one_notice(self):
        with pymupdf.open() as document:
            document.new_page().insert_text((72, 72), "First page")
            document.new_page().insert_text((72, 72), "Second page")
            pdf = document.tobytes()
        with patch("scanner.scan_wait"), patch("scanner.recognize", return_value="مناقصة عامة للتوريد") as ocr:
            events = self.events(self.client.post("/api/scan", data={
                "settings": json.dumps({"api_key": "fixture"}), "notice_file": (io.BytesIO(pdf), "notice.pdf"),
            }))
        self.assertEqual(events[1]["total"], 1)
        self.assertEqual(ocr.call_count, 2)
        self.assertTrue(all(call.args[4] == "image/jpeg" for call in ocr.call_args_list))
        self.assertEqual([e["result"]["title"] for e in events if e["type"] == "result"],
                         ["notice.pdf · صفحة 1", "notice.pdf · صفحة 2"])

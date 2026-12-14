import io
import json
import unittest
from datetime import date
from unittest.mock import patch

from openpyxl import load_workbook

from amendments import merge_amendment_row, select_original
from app import app
from scanner import OCRChain, enrich_amendments
from tender_import import IMPORT_COLUMNS, normalize_import_row, with_image_source
from tender_scope import Listing, is_amendment_row

ISSUER = "جهاز تنمية مدينة رشيد الجديدة"
POST = "https://hotinformation.news/rashid-2/"
ORIGINAL_POST = "https://hotinformation.news/rashid/"
IMAGE = "https://hotinformation.news/wp-content/uploads/rashid-2.jpg"
ORIGINAL_IMAGE = "https://hotinformation.news/wp-content/uploads/rashid.jpg"
SUBJECT = "استئجار عدد 2 سيارة ميكروباص مكيف لنقل العاملين"


class AmendmentMergeTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.original = normalize_import_row({
            "Tender Title(required)": "Public Tender — rental of two microbuses for staff",
            "Title (Arabic)": f"مناقصة عامة — {SUBJECT}",
            "Organization (Arabic)": ISSUER,
            "Deadline": "2026-12-15",
            "Bid Bond Amount": "20000",
            "Bid Bond Currency": "EGP",
            "Description (Arabic)": f"الموضوع: {SUBJECT} | ثمن كراسة الشروط: 299 جنيه | "
                                    "موعد فتح المظاريف الفنية (أو الجلسة): 2026/12/15 | "
                                    "طريقة التقديم والشروط والمستندات المطلوبة: مظروفان مغلقان",
            "Application Language": "English",
        })
        self.update = normalize_import_row({
            "Tender Title(required)": "Corrigendum to Public Tender — rental of two microbuses for staff",
            "Title (Arabic)": f"استدراك مناقصة عامة — {SUBJECT}",
            "Organization (Arabic)": ISSUER,
            "Deadline": "2027-01-11",
            "Description (Arabic)": f"النوع: استدراك مناقصة عامة | الموضوع: {SUBJECT} | "
                                    "موعد فتح المظاريف الفنية (أو الجلسة): 2027/01/11 | "
                                    "طريقة التقديم والشروط والمستندات المطلوبة: وباقي الشروط كما هي",
        })

    def test_verified_original_merges_into_the_dedicated_workbook(self):
        def article(_, url, *args, **kwargs):
            if url == ORIGINAL_POST:
                return [ORIGINAL_IMAGE], "2026-11-17 08:00:00", "tender", ISSUER
            self.assertEqual(url, POST)
            return [IMAGE], "2026-12-14 08:00:00", "tender", ISSUER

        def extract(_, key, image, mime, **kwargs):
            amendment = image == IMAGE.encode()
            return {
                "ocr_model": "fixture", "issues": [],
                "opportunities": [{
                    "amendment": amendment,
                    "original_publication_date": "2026-11-17" if amendment else "",
                    "import_row": self.update if amendment else self.original,
                }],
            }

        posts = {ORIGINAL_POST: Listing(ISSUER, "tender"),
                 "https://hotinformation.news/another/": Listing("جهة أخرى", "tender")}
        with (patch("scanner.posts_published_on", return_value=(posts, 1)) as archive,
              patch("scanner.read_article", side_effect=article) as article_reader,
              patch("scanner.get_source", side_effect=lambda _, url, *args, **kwargs: (url.encode(), url, "image/jpeg")),
              patch("scanner.scan_wait"), patch("scanner.extract_opportunities", side_effect=extract)):
            response = self.client.post("/api/scan", json={
                "api_key": "fixture", "provider": "gemini", "mode": "structured", "direct_url": POST,
            })
            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
            events = [json.loads(line) for line in response.data.splitlines()]
        archive.assert_called_once()
        self.assertEqual(archive.call_args.args[1], date(2026, 11, 17))
        self.assertEqual([call.args[1] for call in article_reader.call_args_list], [POST, ORIGINAL_POST])

        result, = [event["result"] for event in events if event["type"] == "result"]
        opportunity, = result["opportunities"]
        self.assertEqual(opportunity["import_row"]["Official Documents"], IMAGE)
        self.assertFalse(opportunity["import_row"]["Bid Bond Amount"])
        merged = opportunity["amendment_row"]
        data = {"report": json.dumps([merged])}
        exported = self.client.post("/results-amendments.xlsx", data=data)
        self.assertEqual(exported.status_code, 200)
        workbook = load_workbook(io.BytesIO(exported.data))
        self.addCleanup(workbook.close)
        header, values = list(workbook.active.values)
        row = dict(zip(header, values))
        self.assertEqual(header, IMPORT_COLUMNS)
        self.assertEqual(row["Official Documents"], f"{IMAGE}\n{ORIGINAL_IMAGE}\n{POST}\n{ORIGINAL_POST}")
        self.assertEqual(workbook.active.cell(2, header.index("Official Documents") + 1).hyperlink.target, IMAGE)
        self.assertEqual(row["Tender URL"], ORIGINAL_POST)
        self.assertEqual(row["Aggregator Link (invisible)"], POST)
        self.assertEqual(row["Deadline"], "2027-01-11")
        self.assertEqual(row["Bid Bond Amount"], 20000)
        self.assertEqual(row["Application Language"], "English")
        self.assertIn("299 جنيه", row["Description (Arabic)"])
        self.assertIn("مظروفان مغلقان", row["Description (Arabic)"])
        self.assertNotIn("2026/12/15", row["Description (Arabic)"])
        self.assertEqual(self.client.post("/results.xlsx", data=data).status_code, 400)

    def test_unverified_original_keeps_the_current_image_and_reports_the_gap(self):
        row = with_image_source(self.update, IMAGE, POST)
        result = {"article_url": POST, "opportunities": [{"amendment": True, "import_row": row}]}
        chain = OCRChain([("gemini", "fixture")], True)
        with patch("scanner.posts_published_on") as archive:
            pending = enrich_amendments(None, None, chain, result, {})
            with self.assertRaises(StopIteration) as complete:
                next(pending)
        archive.assert_not_called()
        item, = complete.exception.value["opportunities"]
        self.assertNotIn("amendment_row", item)
        self.assertIn("الأصلي", item["amendment_source_note"])
        self.assertEqual(item["import_row"]["Official Documents"], IMAGE)

    def test_same_reference_across_lots_requires_a_clear_subject_match(self):
        def referenced(row, ref):
            return dict(row, **{"Description (Arabic)": row["Description (Arabic)"] + f" | رقم المناقصة أو العملية: {ref}"})

        update = referenced(self.update, "5/2026")
        match = referenced(self.original, "5/2026")
        other = referenced(dict(self.original, **{"Description (Arabic)": "الموضوع: توريد أحبار للطابعات"}), "5/2026")
        self.assertIs(select_original(update, [other, match]), match)
        self.assertIsNone(select_original(update, [match, dict(match)]))
        self.assertIsNone(select_original(update, [referenced(self.original, "6/2026")], direct_link=True))

    def test_explicit_update_beats_default_and_links_are_unique(self):
        original = with_image_source(self.original, IMAGE, ORIGINAL_POST)
        update = with_image_source(self.update, IMAGE, POST)
        row = merge_amendment_row(original, update, language_stated=True)
        self.assertEqual(row["Application Language"], "Arabic")
        self.assertEqual(row["Official Documents"], IMAGE)
        self.assertTrue(is_amendment_row({"Title (Arabic)": "إعادة طرح المناقصة العامة — توريد معدات"}))

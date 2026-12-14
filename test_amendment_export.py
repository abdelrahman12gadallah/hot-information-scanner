import io
import json
import unittest

from openpyxl import load_workbook

from app import app
from ocr import parse_opportunities
from tender_import import IMPORT_COLUMNS, with_image_source
from tender_scope import is_amendment_row


POST = "https://hotinformation.news/corrigendum/"
IMAGE = "https://hotinformation.news/wp-content/uploads/corrigendum.jpg"
ORIGINAL = "https://tenders.example.org/notice/17"


class AmendmentExportTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def parse(self, operation):
        result = parse_opportunities(json.dumps({
            "entity_name": "", "image_status": "readable", "opportunities": [operation],
        }), "gemini", "fixture")
        self.assertFalse(result["issues"])
        return result["opportunities"][0]

    def test_correction_without_original_eligibility_keeps_both_source_links(self):
        operation = {
            "opportunity_type": "practice",
            "Tender Title(required)": "Corrigendum to public practice — supply of A5 paper",
            "Title (Arabic)": "استدراك ممارسة عامة — توريد ورق A5",
            "Tender URL": ORIGINAL,
            "export_description_fields": [
                {"label": "النوع", "value": "استدراك ممارسة عامة", "value_en": "Corrigendum to public practice"},
                {"label": "الموضوع", "value": "تصويب مواصفات ورق A5", "value_en": "Correction to A5 paper specifications"},
            ],
        }
        item = self.parse(operation)
        self.assertTrue(item["amendment"])
        self.assertFalse(item["import_ready"])
        row = with_image_source(item["import_row"], IMAGE, POST)
        standard = dict(row, **{"Tender Title(required)": "Public Tender — office supplies", "Title (Arabic)": "",
                                "Description": "", "Description (Arabic)": "", "Eligible Applicant Category": "Company",
                                "Sectors": "General Goods & Supplies"})
        data = {"report": json.dumps([standard, row])}
        response = self.client.post("/results-amendments.xlsx", data=data)
        self.assertEqual(response.status_code, 200)
        self.assertIn("tender-amendments-", response.headers["Content-Disposition"])
        self.assertEqual(self.client.post("/results.xlsx", data=data).status_code, 400)
        workbook = load_workbook(io.BytesIO(response.data))
        self.addCleanup(workbook.close)
        sheet = workbook.active
        header, result = list(sheet.values)
        self.assertEqual(header, IMPORT_COLUMNS)
        self.assertEqual(result[header.index("Tender Title(required)")], operation["Tender Title(required)"])
        self.assertIsNone(result[header.index("Eligible Applicant Category")])
        self.assertIsNone(result[header.index("Sectors")])
        for label, url in (("Tender URL", ORIGINAL), ("Aggregator Link (invisible)", POST)):
            cell = sheet.cell(row=2, column=header.index(label) + 1)
            self.assertEqual(cell.value, url)
            self.assertEqual(cell.hyperlink.target, url)
        documents = sheet.cell(row=2, column=header.index("Official Documents") + 1)
        self.assertEqual(documents.value.splitlines(), [IMAGE, POST, ORIGINAL])
        self.assertEqual(documents.hyperlink.target, IMAGE)

    def test_postponement_can_be_identified_by_type_field(self):
        self.assertTrue(is_amendment_row({"Tender Title(required)": "Public Tender — microbus rental",
                                         "Description (Arabic)": "النوع: تأجيل المناقصة العامة | الموضوع: استئجار سيارات"}))
        self.assertFalse(is_amendment_row({"Tender Title(required)": "Public Tender — maintenance",
                                          "Description": "Subject: No postponement will be accepted."}))

    def test_export_refuses_empty_dates_and_amended_auctions(self):
        auction = {"Tender Title(required)": "Postponement of Public Auction — leases",
                   "Title (Arabic)": "تأجيل مزايدة علنية"}
        for rows in ([], [auction]):
            with self.subTest(rows=rows):
                response = self.client.post("/results-amendments.xlsx", data={"report": json.dumps(rows)})
                self.assertEqual(response.status_code, 422)

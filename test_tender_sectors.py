import io
import json
import unittest

from openpyxl import load_workbook

from app import app
from ocr import IncompleteResponse, OPPORTUNITY_SCHEMA, parse_opportunities
from tender_import import IMPORT_COLUMNS, import_schema
from tender_sectors import SECTORS, normalize_sectors

CHEMICALS = "Chemicals, Raw Materials & Ingredients"
ENVIRONMENT = "Energy, Environment & Sustainability"
GENERAL_SUPPLIES = "General Goods & Supplies"
WOMENS_RIGHTS = "Human Rights, Child Rights & Women’s Rights"


class TenderSectorTests(unittest.TestCase):
    def test_normalization_uses_exact_names_and_primary_order(self):
        sectors = f" {CHEMICALS} ؛ {ENVIRONMENT}; {CHEMICALS}"
        self.assertEqual(normalize_sectors(sectors), f"{CHEMICALS};{ENVIRONMENT}")
        self.assertEqual(normalize_sectors(["Human Rights, Child Rights & Women's Rights"]), WOMENS_RIGHTS)
        for value in ("Other", "Language and Localization Services", f"{GENERAL_SUPPLIES}, {ENVIRONMENT}"):
            self.assertEqual(normalize_sectors(value), "")

    def test_internal_schema_allows_review_without_weakening_import_requirement(self):
        self.assertEqual(len(SECTORS), 22)
        self.assertEqual(OPPORTUNITY_SCHEMA["properties"]["Sectors"]["items"]["enum"], list(SECTORS))
        self.assertEqual(OPPORTUNITY_SCHEMA["properties"]["Sectors"]["minItems"], 0)
        self.assertEqual(import_schema()["properties"]["Sectors"]["minItems"], 1)
        self.assertNotIn("sector_evidence", IMPORT_COLUMNS)

    def test_issuer_does_not_support_sector_evidence(self):
        operation = self.operation()
        operation["Organization"] = "Hospital issuer"
        operation["Description"] = "The hospital is the issuer."
        operation["Sectors"] = ["Healthcare & Life Sciences"]
        operation["sector_evidence"] = [{"sector": "Healthcare & Life Sciences", "quote": "Hospital issuer"}]
        with self.assertRaisesRegex(IncompleteResponse, "القطاع محتاج مراجعة"):
            self.parse(operation)

    def test_ambiguous_operation_is_flagged_and_valid_operation_is_retained(self):
        unclear = self.operation()
        unclear["Tender Title(required)"] = "Public Tender — unspecified equipment"
        unclear["Title (Arabic)"] = "مناقصة توريد مهمات"
        unclear["Sectors"] = unclear["sector_evidence"] = []
        parsed = self.parse(unclear, self.operation())
        self.assertIn("مناقصة توريد مهمات", parsed["issues"][0])
        self.assertEqual(len(parsed["opportunities"]), 1)
        self.assertEqual(parsed["opportunities"][0]["import_row"]["Sectors"], f"{CHEMICALS};{ENVIRONMENT}")

    def test_json_and_excel_export_the_same_approved_values(self):
        row = self.parse(self.operation())["opportunities"][0]["import_row"]
        data = {"report": json.dumps([row])}
        with app.test_client() as client:
            json_response = client.post("/results.json", data=data)
            excel_response = client.post("/results.xlsx", data=data)
        self.assertEqual(json_response.status_code, 200)
        self.assertEqual(excel_response.status_code, 200)
        exported, = json_response.get_json()
        with io.BytesIO(excel_response.data) as stream:
            workbook = load_workbook(stream)
            header, record = list(workbook.active.values)
            self.assertEqual(header, IMPORT_COLUMNS)
            self.assertEqual(tuple(exported), header)
            self.assertEqual(record[header.index("Sectors")], f"{CHEMICALS};{ENVIRONMENT}")
            self.assertEqual(exported["Sectors"], f"{CHEMICALS};{ENVIRONMENT}")
            self.assertEqual(tuple(row[0] for row in workbook["Lists"].values), SECTORS)
            workbook.close()

    def operation(self):
        return {"opportunity_type": "tender", "Tender Title(required)": "Public Tender — water treatment chemicals",
                "Title (Arabic)": "مناقصة توريد كيماويات معالجة المياه",
                "Eligible Applicant Category": "Company", "Sectors": [CHEMICALS, ENVIRONMENT],
                "applicant_evidence": [{"category": "Company", "basis": "commercial_scope", "quote": "توريد كيماويات"}],
                "sector_evidence": [{"sector": sector, "quote": "كيماويات معالجة المياه"} for sector in (CHEMICALS, ENVIRONMENT)],
                "export_description_fields": [{"label": "الموضوع", "value": "توريد كيماويات معالجة المياه",
                                               "value_en": "Supply of water treatment chemicals"}]}

    def parse(self, *operations):
        payload = {"entity_name": "", "image_status": "readable", "opportunities": operations}
        return parse_opportunities(json.dumps(payload), "gemini", "fixture")

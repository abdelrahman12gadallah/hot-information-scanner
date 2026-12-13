import io
import json
import unittest

from openpyxl import load_workbook

from app import app
from applicant_eligibility import APPLICANT_CATEGORY_COLUMN, APPLICANT_COMBINATIONS, canonical_applicant_category
from ocr import IncompleteResponse, parse_opportunities
from tender_import import IMPORT_COLUMNS


class ApplicantEligibilityTests(unittest.TestCase):
    def operation(self, categories, evidence, conditions=""):
        fields = [{"label": "الموضوع", "value": "توريد أخشاب", "value_en": "Supply of timber"}]
        if conditions:
            fields.append({"label": "طريقة التقديم والشروط والمستندات المطلوبة",
                           "value": conditions, "value_en": conditions})
        return {
            "opportunity_type": "tender", "Tender Title(required)": "Public Tender — supply of timber",
            "Title (Arabic)": "مناقصة توريد أخشاب", "Organization (Arabic)": "جامعة افتراضية",
            APPLICANT_CATEGORY_COLUMN: categories, "applicant_evidence": evidence,
            "Sectors": ["General Goods & Supplies"],
            "sector_evidence": [{"sector": "General Goods & Supplies", "quote": "توريد أخشاب"}],
            "export_description_fields": fields,
        }

    def parse(self, *operations):
        return parse_opportunities(json.dumps({
            "entity_name": "", "image_status": "readable", "opportunities": operations,
        }), "gemini", "fixture")

    def test_commercial_scope_does_not_support_personal_or_institutional_bids(self):
        commercial = {"category": "Company", "basis": "commercial_scope", "quote": "توريد أخشاب"}
        for category in ("Individual", "Institute"):
            with self.subTest(category=category), self.assertRaisesRegex(IncompleteResponse, "فئة المتقدمين محتاجة مراجعة"):
                unsupported = {"category": category, "basis": "commercial_scope", "quote": "توريد أخشاب"}
                self.parse(self.operation(f"Company;{category}", [commercial, unsupported]))
        with self.assertRaisesRegex(IncompleteResponse, "فئة المتقدمين محتاجة مراجعة"):
            issuer = {"category": "Institute", "basis": "explicit", "quote": "جامعة افتراضية"}
            self.parse(self.operation("Company;Institute", [commercial, issuer]))
        row = self.parse(self.operation("Company", [commercial]))["opportunities"][0]["import_row"]
        self.assertEqual(row[APPLICANT_CATEGORY_COLUMN], "Company")

    def test_unresolved_eligibility_is_retained_as_review_issue_only(self):
        unknown = self.operation("", [])
        confirmed = self.operation("Individual", [{"category": "Individual", "basis": "explicit",
                                    "quote": "يجوز للأفراد التقدم بصفتهم الشخصية"}],
                                   "يجوز للأفراد التقدم بصفتهم الشخصية")
        report = self.parse(unknown, confirmed)
        self.assertEqual(len(report["issues"]), 1)
        self.assertIn("فئة المتقدمين محتاجة مراجعة", report["issues"][0])
        self.assertEqual([item["import_row"][APPLICANT_CATEGORY_COLUMN] for item in report["opportunities"]], ["Individual"])

    def test_institute_and_other_explicit_categories_keep_the_same_json_and_excel_format(self):
        conditions = "يجوز للشركات والجامعات تقديم العطاءات"
        evidence = [{"category": category, "basis": "explicit", "quote": conditions}
                    for category in ("Company", "Institute")]
        row = self.parse(self.operation("Company;Institute", evidence, conditions))["opportunities"][0]["import_row"]
        data = {"report": json.dumps([row])}
        with app.test_client() as client:
            json_response = client.post("/results.json", data=data)
            excel_response = client.post("/results.xlsx", data=data)
        self.assertEqual(json_response.status_code, 200)
        self.assertEqual(excel_response.status_code, 200)
        exported, = json_response.get_json()
        self.assertEqual(tuple(exported), IMPORT_COLUMNS)
        self.assertEqual(exported[APPLICANT_CATEGORY_COLUMN], "Company;Institute")
        workbook = load_workbook(io.BytesIO(excel_response.data))
        self.addCleanup(workbook.close)
        header, record = workbook.active.values
        self.assertEqual(header, IMPORT_COLUMNS)
        self.assertEqual(record[header.index(APPLICANT_CATEGORY_COLUMN)], "Company;Institute")
        self.assertEqual(len(APPLICANT_COMBINATIONS), 15)
        self.assertEqual([cell.value for cell in workbook["Lists"]["B"] if cell.value], list(APPLICANT_COMBINATIONS))
        self.assertEqual(workbook.defined_names["TenderApplicantCategories"].attr_text, "'Lists'!$B$1:$B$15")
        self.assertTrue(any(rule.formula1 == "TenderApplicantCategories" for rule in workbook.active.data_validations.dataValidation))

    def test_legacy_spacing_normalizes_without_dropping_institute(self):
        self.assertEqual(canonical_applicant_category("Institute; Company; Company"), "Company;Institute")
        self.assertEqual(canonical_applicant_category("Government; Company"), "")

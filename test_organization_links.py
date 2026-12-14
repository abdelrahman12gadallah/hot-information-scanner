import io
import json
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

from app import app
from organization_links import (
    LINK_COLUMN, checked_printed_website, checked_website, enrich_organization, issuer_name, website_url,
)
from tender_import import IMPORT_COLUMNS

CHILD = "https://www.alexwater.com.eg/2016/tender"
HOME = "https://www.alexwater.com.eg/"
PARENT = "https://www.hcww.com.eg/"


class OrganizationLinkTests(unittest.TestCase):
    def setUp(self):
        self.row = {"Organization (Arabic)": "شَرِكَة مياه الشرب بالاسكندرية", LINK_COLUMN: PARENT}

    def resolve(self, *working):
        with patch("organization_links.checked_website", side_effect=lambda url, _: url if url in working else "") as check:
            enrich_organization(self.row)
        return [call.args[0] for call in check.call_args_list]

    def test_canonical_name_and_child_have_priority_over_parent(self):
        self.assertEqual(self.resolve(CHILD, HOME, PARENT), [CHILD])
        self.assertEqual(self.row["Organization"], "Alexandria Water Company")
        self.assertEqual(self.row[LINK_COLUMN], CHILD)

    def test_try_issuer_homepage_before_parent(self):
        self.assertEqual(self.resolve(HOME, PARENT), [CHILD, HOME])
        self.assertEqual(self.row[LINK_COLUMN], HOME)

    def test_parent_used_when_both_direct_links_fail(self):
        self.assertEqual(self.resolve(PARENT), [CHILD, HOME, PARENT])
        self.assertEqual(self.row[LINK_COLUMN], PARENT)

    def test_parent_in_spreadsheet_and_unsupported_publisher_link(self):
        self.row = {"Organization (Arabic)": "محافظة القاهرة – حي السلام أول", LINK_COLUMN: "https://etenders.gov.eg/tenders"}
        cairo = "https://cairo.gov.eg/"
        self.assertEqual(self.resolve(cairo), [cairo])
        self.assertEqual(self.row[LINK_COLUMN], cairo)

    def test_unknown_district_falls_back_to_cairo_in_either_order(self):
        cairo = "https://cairo.gov.eg/"
        for name in ("حي تجريبي -محافظة القاهرة", "محافظة القاهرة - حي تجريبي"):
            self.row = {"Organization (Arabic)": name, LINK_COLUMN: "https://m.facebook.com/district"}
            with patch("organization_links.checked_printed_website") as print_check:
                self.assertEqual(self.resolve(cairo), [cairo])
                print_check.assert_not_called()
            self.assertEqual(self.row[LINK_COLUMN], cairo)
            self.assertEqual(self.row["Organization (Arabic)"], name)

    def test_verified_district_site_is_preferred_to_cairo(self):
        district = "https://district-office.org/"
        self.row = {"Organization (Arabic)": "حي تجريبي - محافظة القاهرة", LINK_COLUMN: district}
        with (patch("organization_links.checked_printed_website", return_value=district) as print_check,
              patch("organization_links.checked_website") as parent_check):
            enrich_organization(self.row)
        self.assertIn("حي تجريبي", print_check.call_args.args[1])
        parent_check.assert_not_called()
        self.assertEqual(self.row[LINK_COLUMN], district)

    def test_no_issuer_match_or_verified_site(self):
        self.assertIsNone(issuer_name("منظمة العمل الدولية", "UNDP"))
        self.row = {"Organization (Arabic)": "جهة غير معروفة", LINK_COLUMN: "https://hotinformation.news/a"}
        self.assertEqual(self.resolve(), [])
        self.assertEqual(self.row[LINK_COLUMN], "")

    def test_printed_link_for_unlisted_issuer_requires_identity_check(self):
        self.row = {"Organization": "New Organization", LINK_COLUMN: "https://new-organization.org/procurement"}
        with patch("organization_links.checked_printed_website", return_value=self.row[LINK_COLUMN]) as check:
            enrich_organization(self.row)
        self.assertEqual(check.call_args.args[1], ("new organization",))
        self.assertEqual(self.row[LINK_COLUMN], "https://new-organization.org/procurement")

    def test_invalid_and_cross_domain_redirect_links_are_rejected(self):
        for link in ("file:///etc/passwd", "https://127.0.0.1/", "https://alexwater.com.eg@other.org/",
                     "https://other.org:8080/", "https://etenders.gov.eg/",
                     "https://eg.linkedin.com/company/district", "https://www.instagram.com/district/"):
            self.assertEqual(website_url(link), "")
        checked_website.cache_clear()
        self.addCleanup(checked_website.cache_clear)
        with patch("organization_links.requests.Session") as factory, patch("organization_links.public_addresses", return_value=["8.8.8.8"]):
            get = factory.return_value.__enter__.return_value.get
            response = get.return_value.__enter__.return_value
            response.is_redirect = True
            response.headers = {"Location": "https://other.org/"}
            self.assertEqual(checked_website(CHILD, 1), "")
            self.assertEqual(checked_website(CHILD, 1), "")
            self.assertEqual(get.call_count, 1)

    def test_unlisted_site_checks_identity_and_never_opens_private_addresses(self):
        url = "https://new-organization.org/procurement"
        checked_printed_website.cache_clear()
        self.addCleanup(checked_printed_website.cache_clear)
        with patch("organization_links.HTTPSConnectionPool") as factory, patch("organization_links.socket.getaddrinfo") as dns:
            dns.return_value = [(0, 0, 0, "", ("127.0.0.1", 0))]
            self.assertEqual(checked_printed_website(url, ("new organization",), 1), "")
            factory.assert_not_called()
            dns.return_value = [(0, 0, 0, "", ("8.8.8.8", 0))]
            request = factory.return_value.__enter__.return_value.request
            request.return_value.status = 200
            request.return_value.read.return_value = b"<title>Different Publisher</title>"
            self.assertEqual(checked_printed_website(url, ("new organization",), 2), "")
            self.assertEqual(request.call_count, 1)
            request.return_value.read.return_value = b'<meta property="og:site_name" content="New Organization">'
            self.assertEqual(checked_printed_website(url, ("new organization",), 3), url)
            self.assertEqual(factory.call_args.args, ("8.8.8.8",))
            self.assertEqual(factory.call_args.kwargs["server_hostname"], "new-organization.org")
            self.assertEqual(request.call_args.args, ("GET", "/procurement"))

    def test_json_and_excel_preserve_the_27_columns_and_same_link(self):
        row = {**self.row, "Tender Title(required)": "Public Tender — office supplies",
               "Eligible Applicant Category": "Company", "Sectors": "Trade & Tourism",
               "Tender URL": "https://hotinformation.news/tender-example"}
        data = {"report": json.dumps([row])}
        with app.test_client() as client, patch("organization_links.checked_website", return_value=CHILD):
            json_response = client.post("/results.json", data=data)
            excel_response = client.post("/results.xlsx", data=data)
        self.assertEqual(json_response.status_code, 200, json_response.get_data(as_text=True))
        self.assertEqual(excel_response.status_code, 200)
        exported = json_response.get_json()[0]
        workbook = load_workbook(io.BytesIO(excel_response.data), read_only=True)
        headings, body = list(workbook.worksheets[0].values)
        self.assertEqual(tuple(exported), headings)
        self.assertEqual(headings, IMPORT_COLUMNS)
        self.assertEqual(len(headings), 27)
        self.assertEqual(exported[LINK_COLUMN], CHILD)
        self.assertEqual(body[headings.index(LINK_COLUMN)], CHILD)
        self.assertEqual(exported["Tender URL"], row["Tender URL"])

    def test_south_minya_uses_the_same_parent_first_hierarchy_in_both_exports(self):
        ministry = "Ministry of Water Resources and Irrigation"
        authority = "Egyptian Public Authority for Drainage Projects"
        directorate = "General Directorate of Drainage in South Minya"
        expected = f"{ministry} - {authority} - {directorate}"
        expected_ar = "وزارة الموارد المائية والري - الهيئة المصرية العامة لمشروعات الصرف - الإدارة العامة لصرف جنوب المنيا"
        row = {
            "Tender Title(required)": "Public Tender — drainage works",
            "Organization": f"{directorate} - {authority} - {ministry}",
            "Organization (Arabic)": "الإدارة العامة لصرف جنوب المنيا",
            "Eligible Applicant Category": "Company",
            "Sectors": "Real Estate, Construction & Infrastructure",
        }
        data = {"report": json.dumps([row])}
        with app.test_client() as client, patch("organization_links.checked_website", side_effect=lambda url, _: url):
            json_response = client.post("/results.json", data=data)
            excel_response = client.post("/results.xlsx", data=data)
        self.assertEqual(json_response.status_code, 200)
        self.assertEqual(excel_response.status_code, 200)
        exported, = json_response.get_json()
        workbook = load_workbook(io.BytesIO(excel_response.data), read_only=True)
        self.addCleanup(workbook.close)
        headers, record = list(workbook.active.values)
        self.assertEqual(headers, IMPORT_COLUMNS)
        self.assertEqual(record[headers.index("Organization")], exported["Organization"])
        self.assertEqual(record[headers.index("Organization (Arabic)")], exported["Organization (Arabic)"])
        self.assertEqual(exported["Organization"], expected)
        self.assertEqual(exported["Organization (Arabic)"], expected_ar)
        self.assertEqual(exported[LINK_COLUMN], "https://mwri.gov.eg/")

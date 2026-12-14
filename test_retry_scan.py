import io
import json
import unittest
from time import monotonic, sleep
from unittest.mock import patch

import pymupdf

from app import app
from ocr import ScanError
from scan_jobs import ScanJobs
from scanner import reconcile_retry


class RetryScanTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.job_path = "/api/scan-jobs/" + "d" * 32
        jobs = patch("app.scan_jobs", ScanJobs())
        jobs.start()
        self.addCleanup(jobs.stop)

    def finished(self, after=0):
        deadline = monotonic() + 3
        events = []
        while monotonic() < deadline:
            payload = self.client.get(f"{self.job_path}?after={after}").get_json()
            events.extend(payload["events"])
            after = payload["next"]
            if payload["done"]:
                return after, events
            sleep(0.01)
        self.fail("Scan job did not finish")

    def test_retry_fetches_only_failed_image_and_replays_same_request_safely(self):
        site = "https://hotinformation.news"
        good, bad = [f"{site}/wp-content/uploads/{name}.jpg" for name in ("good", "bad")]
        initial = {"api_key": "fixture", "direct_url": f"{site}/notice/"}
        with (patch("scanner.read_article", return_value=([good, bad], None, "tender", "Notice")) as article,
              patch("scanner.get_source", return_value=(b"image", "", "image/jpeg")) as download,
              patch("scanner.recognize", side_effect=["مناقصة عامة", ScanError("failed"), "مناقصة عامة"]) as ocr,
              patch("scanner.scan_wait")):
            self.assertEqual(self.client.post(self.job_path, json=initial).status_code, 202)
            cursor, events = self.finished()
            good_result, bad_result = [event["result"] for event in events if event["type"] == "result"]
            self.assertEqual((good_result["status"], bad_result["status"]), ("ok", "error"))
            retry = {"api_key": "fixture", "retry_token": "e" * 32, "after": cursor}
            self.assertEqual(self.client.post(self.job_path + "/retry", json=retry).status_code, 202)
            _, events = self.finished(cursor)
            self.assertEqual(self.client.post(self.job_path + "/retry", json=retry).status_code, 202)
        article.assert_called_once()
        self.assertEqual([call.args[1] for call in download.call_args_list], [good, bad, bad])
        self.assertEqual(ocr.call_count, 3)
        replacement, = [event for event in events if event["type"] == "retry_result"]
        self.assertEqual(replacement["target_id"], bad_result["result_id"])
        self.assertEqual(replacement["results"][0]["status"], "ok")
        self.assertNotEqual(replacement["target_id"], good_result["result_id"])

    def test_pdf_retry_reuses_upload_and_renders_only_failed_page(self):
        with pymupdf.open() as pdf:
            pdf.new_page()
            pdf.new_page()
            data = pdf.tobytes()
        from scanner import upload_images

        with (patch("scanner.upload_images", wraps=upload_images) as render,
              patch("scanner.recognize", side_effect=["مناقصة عامة", ScanError("failed"), "مناقصة عامة"]) as ocr,
              patch("scanner.scan_wait")):
            response = self.client.post(self.job_path, data={
                "settings": json.dumps({"api_key": "fixture"}),
                "notice_file": (io.BytesIO(data), "notice.pdf"),
            })
            self.assertEqual(response.status_code, 202)
            cursor, _ = self.finished()
            response = self.client.post(self.job_path + "/retry", json={
                "api_key": "fixture", "retry_token": "e" * 32, "after": cursor,
            })
            self.assertEqual(response.status_code, 202)
            _, events = self.finished(cursor)
        self.assertEqual(render.call_args.kwargs["only_pages"], {2})
        self.assertEqual(ocr.call_count, 3)
        result, = [event["results"][0] for event in events if event["type"] == "retry_result"]
        self.assertEqual(result["source_page"], 2)
        self.assertEqual(result["status"], "ok")

    def test_partial_retry_keeps_confirmed_rows_and_deduplicates_new_read(self):
        def item(title):
            return {"title": title, "import_row": {"Tender Title(required)": title}}

        verified = item("Public Tender — supplies")
        recovered = item("Public Tender — equipment")
        old = {"status": "partial", "opportunities": [verified], "issues": ["one missing"]}
        retry = {"status": "ok", "opportunities": [item("Public Tender — supplies"), recovered]}
        reconciled = reconcile_retry(old, retry)
        self.assertEqual(reconciled["opportunities"], [verified, recovered])
        self.assertIs(reconciled["opportunities"][0], verified)
        self.assertEqual(reconciled["status"], "ok")

        retry = {"status": "no_opportunities", "opportunities": []}
        reconciled = reconcile_retry(old, retry)
        self.assertEqual(reconciled["opportunities"], [verified])
        self.assertEqual(reconciled["status"], "partial")

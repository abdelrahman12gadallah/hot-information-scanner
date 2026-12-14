import io
import json
import unittest
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

import pymupdf
from requests import Response

from app import app
from ocr import ScanError, TemporaryProviderError
from scan_jobs import ScanJobs
from scanner import OCRChain, ScanCancelled, reconcile_retry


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

    def test_retry_waits_for_gemini_and_recovers_only_the_failed_image(self):
        site = "https://hotinformation.news"
        good, bad = [f"{site}/wp-content/uploads/{name}.jpg" for name in ("good", "bad")]
        clock = 100.0

        def pause(seconds, _):
            nonlocal clock
            clock += seconds

        def response(status, *, retry_after=None):
            reply = Response()
            reply.status_code = status
            operation = {
                "opportunity_type": "tender",
                "Tender Title(required)": "Public Tender — supplies",
                "Title (Arabic)": "مناقصة عامة للتوريد",
                "Eligible Applicant Category": "Company",
                "applicant_evidence": [{"category": "Company", "basis": "commercial_scope", "quote": "supplies"}],
                "Sectors": ["General Goods & Supplies"],
                "sector_evidence": [{"sector": "General Goods & Supplies", "quote": "supplies"}],
                "export_description_fields": [{"label": "النوع", "value": "مناقصة عامة", "value_en": "Public Tender"}],
            }
            content = json.dumps({"entity_name": "", "image_status": "readable", "opportunities": [operation]})
            body = {"candidates": [{"content": {"parts": [{"text": content}]}}]}
            reply._content = json.dumps(body).encode()
            if retry_after is not None:
                reply.headers["Retry-After"] = str(retry_after)
            return reply

        upstream = [response(200), response(503), response(503),
                    response(503, retry_after=14), response(503), response(200)]
        initial = {"api_key": "fixture", "provider": "gemini", "mode": "structured", "direct_url": f"{site}/notice/"}
        with (patch("scanner.read_article", return_value=([good, bad], None, "tender", "Notice")),
              patch("scanner.get_source", return_value=(b"image", "", "image/jpeg")) as download,
              patch("scanner.ScanSession.post", side_effect=upstream) as post,
              patch("scanner.monotonic", side_effect=lambda: clock),
              patch("scanner.scan_wait", side_effect=pause),
              self.assertLogs("ocr", level="WARNING")):
            self.assertEqual(self.client.post(self.job_path, json=initial).status_code, 202)
            cursor, events = self.finished()
            self.assertEqual([event["seconds"] for event in events if event["type"] == "provider_wait"], [6])
            first, failed = [event["result"] for event in events if event["type"] == "result"]
            self.assertEqual((first["status"], failed["status"]), ("ok", "error"))
            retry = {"api_key": "fixture", "provider": "gemini", "retry_token": "e" * 32, "after": cursor}
            self.assertEqual(self.client.post(self.job_path + "/retry", json=retry).status_code, 202)
            _, events = self.finished(cursor)
        self.assertEqual([event["seconds"] for event in events if event["type"] == "provider_wait"], [14, 25])
        replacement, = [event for event in events if event["type"] == "retry_result"]
        self.assertEqual(replacement["target_id"], failed["result_id"])
        self.assertEqual(replacement["results"][0]["status"], "ok")
        self.assertEqual([call.args[1] for call in download.call_args_list], [good, bad, bad])
        self.assertEqual([call.kwargs["timeout"] for call in post.call_args_list], [(10, 180)] * 6)

    def test_cancelled_wait_does_not_send_another_ocr_request(self):
        cancelled = Event()
        chain = OCRChain([("gemini", "fixture")], False, cancelled=cancelled)
        with patch("scanner.recognize", side_effect=TemporaryProviderError("HTTP 503")) as ocr:
            reading = chain.read_image(None, b"image", "image/jpeg")
            self.assertEqual(next(reading)["type"], "provider_wait")
            cancelled.set()
            with self.assertRaises(ScanCancelled):
                next(reading)
        ocr.assert_called_once()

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

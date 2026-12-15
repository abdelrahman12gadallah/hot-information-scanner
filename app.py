import io
import json
import logging
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Thread
from zipfile import ZIP_DEFLATED, ZipFile

import requests
from flask import Flask, Response, jsonify, render_template, request, send_file
from waitress import serve
from werkzeug.exceptions import RequestEntityTooLarge

from applicant_eligibility import APPLICANT_CATEGORY_COLUMN
from notice_upload import UPLOAD_LIMIT, read_notice_upload
from ocr import DEFAULT_PROVIDER, GEMINI_STRUCTURED_MODEL, PROVIDERS, STRUCTURED_PROVIDERS, ScanError
from scan_jobs import ScanJobs
from scanner import (
    CATEGORY_URL, MAX_PAGES, MAX_START_PAGE, SOURCE_TIMEZONE, archive_notices, posts_published_on, retry_scan, scan, source_url,
)
from tender_excel import build_tender_workbook
from tender_import import AGGREGATOR_COLUMN, DOCUMENTS_COLUMN, IMPORT_COLUMNS, REQUIRED_TITLE, normalize_import_row
from tender_scope import is_amendment_row, is_in_scope_row
from tender_sectors import SECTOR_COLUMN

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8192
REPORT_LIMIT = 16 * 1024 * 1024
MAX_FALLBACKS = 3
SCAN_HEARTBEAT_SECONDS = 10
scan_jobs = ScanJobs()
PROJECT_FILES = (
    "app.py", "scanner.py", "scan_jobs.py", "notice_upload.py", "ocr.py", "tender_import.py", "tender_excel.py", "tender_scope.py", "amendments.py",
    "organization_reference.py", "organization_reference.json", "organization_links.py", "organization_directory.json",
    "applicant_eligibility.py", "tender_sectors.py", "tender_description.py", "requirements.txt", "README.md",
    "templates/index.html", "static/app.css", "static/app.js", "Run-Scanner.bat", "run_local.py",
)


@app.get("/")
def home():
    return render_template(
        "index.html", category_url=CATEGORY_URL, max_pages=MAX_PAGES, max_start_page=MAX_START_PAGE,
        providers=PROVIDERS, default_provider=DEFAULT_PROVIDER, structured_model=GEMINI_STRUCTURED_MODEL,
        structured_providers=STRUCTURED_PROVIDERS, max_fallbacks=MAX_FALLBACKS,
        today=datetime.now(SOURCE_TIMEZONE).date().isoformat(), upload_limit=UPLOAD_LIMIT,
    )


@app.get("/source.zip")
def download_source():
    archive = io.BytesIO()
    with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
        for filename in PROJECT_FILES:
            bundle.write(Path(__file__).resolve().parent / filename, f"hot-information-scanner/{filename}")
    archive.seek(0)
    return send_file(archive, mimetype="application/zip", as_attachment=True, download_name="hot-information-scanner.zip")


def json_download(data, filename):
    return Response(json.dumps(data, ensure_ascii=False, indent=2) + "\n", headers={
        "Content-Type": "application/json; charset=utf-8",
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


@app.get("/opportunity-import-template.json")
def download_import_template():
    return json_download([dict.fromkeys(IMPORT_COLUMNS, "")], "opportunity-import-tender-v1.7.0-template.json")


def read_export_payload():
    request.max_content_length = REPORT_LIMIT
    request.max_form_memory_size = REPORT_LIMIT
    try:
        return json.loads(request.form.get("report", ""))
    except (ValueError, RecursionError):
        raise ValueError("النتائج مش بصيغة JSON صالحة.") from None


def import_rows(records, *, amendments_only=False):
    if not isinstance(records, list):
        raise ValueError("تنزيل Excel متاح لنتائج الاستخراج المنظّم.")
    rows = []
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("ملف الاستيراد فيه عملية بصيغة غير صالحة.")
        # The scanner has already applied the default for an unstated currency.
        row = normalize_import_row(record, default_bond_currency="Bid Bond Currency" not in record)
        if not row[REQUIRED_TITLE]:
            raise ValueError("عنوان المناقصة مطلوب لكل عملية.")
        if is_in_scope_row(row):
            if amendments_only:
                if is_amendment_row(row):
                    links = [*row[DOCUMENTS_COLUMN].splitlines(), row[AGGREGATOR_COLUMN], row["Tender URL"]]
                    row[DOCUMENTS_COLUMN] = "\n".join(dict.fromkeys(link for link in links if link))
                    rows.append(row)
                continue
            if not row[APPLICANT_CATEGORY_COLUMN]:
                raise ValueError(f"راجع تصنيف المتقدمين في الصف {len(rows) + 2}. القيم المعتمدة Company أو Individual أو Ngo أو Institute.")
            if not row[SECTOR_COLUMN]:
                raise ValueError(f"تصنيف قطاع معتمد مطلوب في الصف {len(rows) + 2}. اعمل الفحص تاني لو النتيجة قديمة.")
            rows.append(row)
    return rows


@app.post("/results.json")
def download_results():
    try:
        report = read_export_payload()
        if isinstance(report, list):
            report = import_rows(report)
    except ValueError as error:
        return {"error": str(error)}, 400
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S")
    if isinstance(report, list):
        return json_download(report, f"opportunity-import-tender-{timestamp}.json")
    if not isinstance(report, dict) or not isinstance(report.get("results"), list):
        return {"error": "ملف النتائج ناقص."}, 400
    return json_download(report, f"hot-information-tenders-{timestamp}.json")


@app.post("/results.xlsx")
def download_excel():
    return excel_download()


@app.post("/results-amendments.xlsx")
def download_amendments():
    return excel_download(amendments_only=True)


def excel_download(*, amendments_only=False):
    try:
        rows = import_rows(read_export_payload(), amendments_only=amendments_only)
    except ValueError as error:
        return {"error": str(error)}, 400
    if amendments_only and not rows:
        return {"error": "مفيش تأجيلات أو استدراكات في نتائج الفحص."}, 422
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S")
    prefix = "tender-amendments" if amendments_only else "opportunity-import-tender"
    response = send_file(
        build_tender_workbook(rows, amendments_only=amendments_only),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"{prefix}-{timestamp}.xlsx",
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def stream_scan(events):
    pending = Queue(maxsize=1)
    cancelled = Event()
    end = object()

    def enqueue(item):
        while not cancelled.is_set():
            try:
                pending.put(item, timeout=1)
                return True
            except Full:
                continue
        return False

    def produce():
        try:
            for event in events:
                if not enqueue(json.dumps(event, ensure_ascii=False) + "\n"):
                    return
        except Exception as error:
            app.logger.error("Scan failed (%s)", type(error).__name__)
            enqueue(json.dumps({"type": "fatal", "message": "حصل خطأ أثناء الفحص."}, ensure_ascii=False) + "\n")
        finally:
            try:
                events.close()
            finally:
                enqueue(end)

    Thread(target=produce, daemon=True).start()
    try:
        while True:
            try:
                item = pending.get(timeout=SCAN_HEARTBEAT_SECONDS)
            except Empty:
                yield "\n"
                continue
            if item is end:
                break
            yield item
    finally:
        cancelled.set()


def parse_publication_date(value):
    try:
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError
        day = date.fromisoformat(value)
    except ValueError:
        raise ValueError("اختاري تاريخ نشر صالح من التقويم.") from None
    if day > datetime.now(SOURCE_TIMEZONE).date():
        raise ValueError("اختاري تاريخ النهارده أو يوم قبله.")
    return day


def scan_credentials(data, mode):
    fallbacks = data.get("fallbacks", [])
    if not isinstance(fallbacks, list) or len(fallbacks) > MAX_FALLBACKS:
        raise ValueError(f"تقدر تضيف لحد {MAX_FALLBACKS} بدائل.")

    credentials = []
    used_keys = set()
    for index, entry in enumerate([data, *fallbacks]):
        if not isinstance(entry, dict):
            raise ValueError("بيانات المزوّد البديل مش صالحة.")
        provider = entry.get("provider", "google_cloud_vision" if index == 0 else None)
        if not isinstance(provider, str) or provider not in PROVIDERS:
            raise ValueError("اختار مزوّد API من القائمة.")
        if mode == "structured" and provider not in STRUCTURED_PROVIDERS:
            raise ValueError("استخدم Gemini أو OpenRouter للاستخراج المنظّم.")
        key = entry.get("api_key")
        if not isinstance(key, str) or not re.fullmatch(r"[!-~]{1,512}", key.strip()):
            raise ValueError(f"اكتب مفتاح API صالح لـ {PROVIDERS[provider].label}.")
        key = key.strip()
        if key in used_keys:
            raise ValueError("كل مفتاح API يتضاف مرة واحدة.")
        credentials.append((provider, key))
        used_keys.add(key)
    return credentials


def scan_events(data, *, cancelled=None, upload=None):
    if not isinstance(data, dict):
        raise ValueError("بيانات الطلب مش صالحة.")
    mode = data.get("mode", "raw")
    if mode not in ("raw", "structured"):
        raise ValueError("اختار وضع الفحص من القائمة.")
    credentials = scan_credentials(data, mode)
    provider, key = credentials[0]
    if upload is not None or "direct_url" in data:
        if any(field in data for field in ("publication_date", "notice_url", "start_page", "page_count")):
            raise ValueError("اختاري طريقة فحص واحدة.")
        if upload is not None:
            if "direct_url" in data:
                raise ValueError("اختاري رفع ملف أو رابط إعلان.")
            return scan(key, 1, 1, provider, mode, credentials[1:], upload=upload, cancelled=cancelled)
        selected = data["direct_url"]
        if (not isinstance(selected, str) or len(selected) > 2048
                or not selected.startswith(("https://", "http://"))
                or not (direct_url := source_url(CATEGORY_URL, selected))):
            raise ValueError("حطي رابط صفحة إعلان من Hot Information.")
        return scan(key, 1, 1, provider, mode, credentials[1:], direct_url=direct_url, cancelled=cancelled)

    publication_date = data.get("publication_date")
    notice_url = None
    if "notice_url" in data:
        selected = data["notice_url"]
        if publication_date is None:
            raise ValueError("اختاري تاريخ النشر قبل فحص إعلان واحد.")
        if (not isinstance(selected, str) or len(selected) > 2048
                or not selected.startswith("https://")
                or not (notice_url := source_url(CATEGORY_URL, selected))):
            raise ValueError("اختاري إعلان صالح من قائمة إعلانات التاريخ.")
    if publication_date is not None:
        day = parse_publication_date(publication_date)
        return scan(key, 1, 1, provider, mode, credentials[1:], publication_date=day,
                    notice_url=notice_url, cancelled=cancelled)

    start_page = data.get("start_page")
    page_count = data.get("page_count")
    if type(start_page) is not int or not 1 <= start_page <= MAX_START_PAGE:
        raise ValueError(f"رقم البداية لازم يكون من 1 لحد {MAX_START_PAGE}.")
    if type(page_count) is not int or not 1 <= page_count <= MAX_PAGES:
        raise ValueError(f"عدد الصفحات لازم يكون من 1 لحد {MAX_PAGES}.")

    return scan(key, start_page, page_count, provider, mode, credentials[1:], cancelled=cancelled)


def read_scan_request(*, cancelled=None):
    if request.mimetype != "multipart/form-data":
        return scan_events(request.get_json(silent=True), cancelled=cancelled), None

    request.max_content_length = UPLOAD_LIMIT + 32 * 1024
    file = request.files.get("notice_file")
    if not file:
        raise ValueError("اختاري ملف الإعلان الأول.")
    try:
        data = json.loads(request.form.get("settings", ""))
    except (ValueError, RecursionError):
        raise ValueError("بيانات طلب الفحص مش صالحة.") from None
    upload = read_notice_upload(file)
    return scan_events(data, cancelled=cancelled, upload=upload), upload


@app.errorhandler(RequestEntityTooLarge)
def request_too_large(_error):
    return {"error": "حجم الطلب أكبر من الحد المسموح."}, 413


@app.post("/api/scan")
def start_scan():
    try:
        events, _ = read_scan_request()
    except ValueError as error:
        return {"error": str(error)}, 400
    return Response(stream_scan(events), content_type="application/x-ndjson; charset=utf-8", headers={
        "Cache-Control": "no-store, no-transform",
        "X-Accel-Buffering": "no",
        "X-Content-Type-Options": "nosniff",
    })


def scan_job_response(payload, status=200):
    response = jsonify(payload)
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/notices")
def list_notices():
    try:
        day = parse_publication_date(request.args.get("publication_date"))
    except ValueError as error:
        return scan_job_response({"error": str(error)}, 400)
    try:
        with requests.Session() as source:
            source.headers["User-Agent"] = "HotInformationOCR/1.0"
            posts, _ = posts_published_on(source, day)
    except ScanError as error:
        return scan_job_response({"error": str(error)}, 502)
    return scan_job_response({"publication_date": day.isoformat(), "notices": archive_notices(posts)})


@app.route("/api/scan-jobs/<job_id>", methods=("GET", "POST", "DELETE"))
def scan_job(job_id):
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        return scan_job_response({"error": "معرّف الفحص مش صالح."}, 404)
    if request.method == "POST":
        cancelled = Event()
        try:
            events, upload = read_scan_request(cancelled=cancelled)
        except ValueError as error:
            return scan_job_response({"error": str(error)}, 400)
        if not scan_jobs.start(job_id, events, cancelled=cancelled, upload=upload):
            return scan_job_response({"error": "خدمة الفحص مشغولة حاليًا. جرّب بعد شوية."}, 503)
        return scan_job_response({"accepted": True}, 202)

    if request.method == "DELETE":
        if scan_jobs.stop(job_id):
            return scan_job_response({"accepted": True})
        return scan_job_response({"error": "الفحص المطلوب مش متاح للإيقاف."}, 404)

    after = request.args.get("after", "0")
    if not re.fullmatch(r"[0-9]{1,8}", after):
        return scan_job_response({"error": "مؤشر متابعة الفحص مش صالح."}, 400)
    snapshot = scan_jobs.snapshot(job_id, int(after))
    if snapshot is None:
        return scan_job_response({"error": "الفحص السابق مش متاح. ابدأ فحص جديد."}, 404)
    return scan_job_response(snapshot)


@app.post("/api/scan-jobs/<job_id>/retry")
def retry_job(job_id):
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        return scan_job_response({"error": "معرّف الفحص مش صالح."}, 404)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return scan_job_response({"error": "بيانات المحاولة مش صالحة."}, 400)
    token, after = data.get("retry_token"), data.get("after")
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token) or type(after) is not int or after < 0:
        return scan_job_response({"error": "بيانات المحاولة مش صالحة."}, 400)

    def create_events(mode, targets, upload, cancelled):
        return retry_scan(scan_credentials(data, mode), mode, targets, upload, cancelled)

    try:
        status = scan_jobs.retry(job_id, token, after, create_events)
    except ValueError as error:
        return scan_job_response({"error": str(error)}, 400)
    if status == 202:
        return scan_job_response({"accepted": True}, status)
    message = {
        404: "انتهت صلاحية جلسة الفحص السابقة.",
        409: "مفيش أخطاء جاهزة لإعادة الفحص. لو الفحص لسه شغّال استني لحد ما يخلص.",
        503: "خدمة الفحص مشغولة حاليًا. جرّبي بعد شوية.",
    }[status]
    return scan_job_response({"error": message}, status)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    serve(app, host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "3000")), threads=6)

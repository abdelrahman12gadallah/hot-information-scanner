import io
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from flask import Flask, Response, render_template, request, send_file
from waitress import serve

from ocr import DEFAULT_PROVIDER, GEMINI_STRUCTURED_MODEL, PROVIDERS, STRUCTURED_PROVIDERS
from scanner import CATEGORY_URL, MAX_PAGES, MAX_START_PAGE, scan
from tender_import import IMPORT_COLUMNS, REQUIRED_TITLE, normalize_import_row

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8192
REPORT_LIMIT = 16 * 1024 * 1024
MAX_FALLBACKS = 3
PROJECT_FILES = (
    "app.py", "scanner.py", "ocr.py", "tender_import.py", "requirements.txt", "README.md",
    "templates/index.html", "static/app.css", "static/app.js",
)


@app.get("/")
def home():
    return render_template(
        "index.html", category_url=CATEGORY_URL, max_pages=MAX_PAGES, max_start_page=MAX_START_PAGE,
        providers=PROVIDERS, default_provider=DEFAULT_PROVIDER, structured_model=GEMINI_STRUCTURED_MODEL,
        structured_providers=STRUCTURED_PROVIDERS, max_fallbacks=MAX_FALLBACKS,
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
    return json_download([dict.fromkeys(IMPORT_COLUMNS)], "opportunity-import-tender-v1.7.0-template.json")


@app.post("/results.json")
def download_results():
    request.max_content_length = REPORT_LIMIT
    request.max_form_memory_size = REPORT_LIMIT
    try:
        report = json.loads(request.form.get("report", ""))
    except (ValueError, RecursionError):
        return {"error": "النتائج مش بصيغة JSON صالحة."}, 400
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S")
    if isinstance(report, list):
        rows = []
        for record in report:
            if not isinstance(record, dict):
                return {"error": "ملف الاستيراد فيه عملية بصيغة غير صالحة."}, 400
            row = normalize_import_row(record)
            if not row[REQUIRED_TITLE]:
                return {"error": "عنوان المناقصة مطلوب لكل عملية."}, 400
            rows.append(row)
        return json_download(rows, f"opportunity-import-tender-{timestamp}.json")
    if not isinstance(report, dict) or not isinstance(report.get("results"), list):
        return {"error": "ملف النتائج ناقص."}, 400
    return json_download(report, f"hot-information-tenders-{timestamp}.json")


@app.post("/api/scan")
def start_scan():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return {"error": "بيانات الطلب مش صالحة."}, 400
    mode = data.get("mode", "raw")
    if mode not in ("raw", "structured"):
        return {"error": "اختار وضع الفحص من القائمة."}, 400
    fallbacks = data.get("fallbacks", [])
    if not isinstance(fallbacks, list) or len(fallbacks) > MAX_FALLBACKS:
        return {"error": f"تقدر تضيف لحد {MAX_FALLBACKS} بدائل."}, 400

    credentials = []
    used_keys = set()
    for index, entry in enumerate([data, *fallbacks]):
        if not isinstance(entry, dict):
            return {"error": "بيانات المزوّد البديل مش صالحة."}, 400
        provider = entry.get("provider", "google_cloud_vision" if index == 0 else None)
        if not isinstance(provider, str) or provider not in PROVIDERS:
            return {"error": "اختار مزوّد API من القائمة."}, 400
        if mode == "structured" and provider not in STRUCTURED_PROVIDERS:
            return {"error": "استخدم Gemini أو OpenRouter للاستخراج المنظّم."}, 400
        key = entry.get("api_key")
        if not isinstance(key, str) or not re.fullmatch(r"[!-~]{1,512}", key.strip()):
            return {"error": f"اكتب مفتاح API صالح لـ {PROVIDERS[provider].label}."}, 400
        key = key.strip()
        if key in used_keys:
            return {"error": "كل مفتاح API يتضاف مرة واحدة."}, 400
        credentials.append((provider, key))
        used_keys.add(key)

    start_page = data.get("start_page")
    page_count = data.get("page_count")
    if type(start_page) is not int or not 1 <= start_page <= MAX_START_PAGE:
        return {"error": f"رقم البداية لازم يكون من 1 لحد {MAX_START_PAGE}."}, 400
    if type(page_count) is not int or not 1 <= page_count <= MAX_PAGES:
        return {"error": f"عدد الصفحات لازم يكون من 1 لحد {MAX_PAGES}."}, 400

    def events():
        try:
            provider, key = credentials[0]
            for event in scan(key, start_page, page_count, provider, mode, credentials[1:]):
                yield json.dumps(event, ensure_ascii=False) + "\n"
        except Exception as error:
            app.logger.error("Scan failed (%s)", type(error).__name__)
            yield json.dumps({"type": "fatal", "message": "حصل خطأ أثناء الفحص."}, ensure_ascii=False) + "\n"

    return Response(events(), content_type="application/x-ndjson; charset=utf-8", headers={
        "Cache-Control": "no-store, no-transform",
        "X-Accel-Buffering": "no",
        "X-Content-Type-Options": "nosniff",
    })


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    serve(app, host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "3000")), threads=6)

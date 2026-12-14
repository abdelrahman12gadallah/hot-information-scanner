import re
from dataclasses import dataclass
from pathlib import PurePosixPath

import pymupdf

from ocr import ScanError

UPLOAD_LIMIT = 12 * 1024 * 1024
PDF_PAGE_LIMIT = 30
PDF_RENDER_SIDE = 2800


@dataclass(frozen=True)
class NoticeUpload:
    filename: str
    data: bytes
    mime_type: str


def read_notice_upload(file):
    filename = PurePosixPath((file.filename or "").replace("\\", "/")).name
    filename = re.sub(r"[\x00-\x1f\x7f]", "", filename)[:255] or "إعلان مرفوع"
    data = file.read(UPLOAD_LIMIT + 1)
    if len(data) > UPLOAD_LIMIT:
        raise ValueError("الحد الأقصى لملف الإعلان 12 ميجابايت.")
    if data.startswith(b"%PDF-"):
        mime_type = "application/pdf"
    elif data.startswith(b"\xff\xd8\xff"):
        mime_type = "image/jpeg"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime_type = "image/png"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        mime_type = "image/webp"
    else:
        raise ValueError("ارفعي صورة JPG أو PNG أو WebP، أو ملف PDF صالح.")
    if mime_type == "application/pdf":
        try:
            with pymupdf.open(stream=data, filetype="pdf") as document:
                if document.needs_pass:
                    raise ValueError("ملف PDF محمي بكلمة مرور.")
                if not 1 <= len(document) <= PDF_PAGE_LIMIT:
                    raise ValueError(f"ملف PDF لازم يحتوي على صفحة واحدة إلى {PDF_PAGE_LIMIT} صفحة.")
        except pymupdf.FileDataError:
            raise ValueError("ملف PDF تالف أو غير صالح.") from None
    return NoticeUpload(filename, data, mime_type)


def upload_images(upload, *, only_pages=None):
    if upload.mime_type != "application/pdf":
        yield None, upload.data, upload.mime_type
        return

    with pymupdf.open(stream=upload.data, filetype="pdf") as document:
        for number, page in enumerate(document, 1):
            if only_pages is not None and number not in only_pages:
                continue
            try:
                bounds = page.rect
                scale = min(3, PDF_RENDER_SIDE / max(bounds.width, bounds.height))
                image = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB)
                yield number, image.tobytes("jpg", jpg_quality=90), "image/jpeg"
            except (ValueError, RuntimeError, ZeroDivisionError):
                yield number, ScanError("تعذّر قراءة صفحة PDF دي."), None

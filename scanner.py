import re
from datetime import datetime, timezone
from time import monotonic, sleep
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup

from ocr import (
    GEMINI_STRUCTURED_MODEL, IMAGE_PAUSE_SECONDS, PROVIDERS, ScanError, StopScan,
    TemporaryProviderError, extract_opportunities, recognize,
)
from tender_import import AGGREGATOR_COLUMN, SOURCE_COLUMN

SOURCE = "https://hotinformation.news"
CATEGORY_PATH = "/category/مناقصات/"
CATEGORY_URL = requests.Request("GET", SOURCE + CATEGORY_PATH).prepare().url
MAX_PAGES = 5
MAX_START_PAGE = 100_000
SOURCE_HOSTS = {"hotinformation.news", "www.hotinformation.news"}
HTML_LIMIT = 3 * 1024 * 1024
IMAGE_LIMIT = 6 * 1024 * 1024


def source_url(base, link):
    if not link:
        return None
    try:
        parts = urlsplit(urljoin(base, link))
        if parts.scheme not in {"http", "https"} or parts.netloc.lower() not in SOURCE_HOSTS:
            return None
        path = parts.path or "/"
        path = re.sub(r"%[0-9a-fA-F]{2}", lambda match: match[0].upper(), path)
        return urlunsplit(("https", "hotinformation.news", path, parts.query, ""))
    except ValueError:
        return None


def get_source(session, url, limit, *, image=False):
    try:
        for _ in range(4):
            with session.get(url, timeout=(5, 12), stream=True, allow_redirects=False) as response:
                if response.is_redirect:
                    url = source_url(url, response.headers.get("Location"))
                    if not url:
                        raise ScanError("رابط التحويل خارج موقع المصدر.")
                    continue

                if response.status_code == 429:
                    raise StopScan("المصدر طلب تقليل عدد الطلبات. جرّب مرة تانية بعد شوية.")
                if not response.ok:
                    raise ScanError(f"المصدر رجّع خطأ HTTP {response.status_code}.")

                content_type = response.headers.get("Content-Type", "").partition(";")[0].lower()
                if image and content_type not in {"image/jpeg", "image/png", "image/webp", "image/gif", "image/bmp", "image/tiff"}:
                    raise ScanError("الرابط مش راجع بصورة بصيغة مدعومة.")
                if not image and content_type not in {"text/html", "application/xhtml+xml"}:
                    raise ScanError("المصدر مش راجع بصفحة HTML.")

                data = bytearray()
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    data.extend(chunk)
                    if len(data) > limit:
                        raise ScanError("حجم الملف أكبر من الحد المسموح.")
                return bytes(data), url, content_type

        raise ScanError("رابط المصدر فيه تحويلات كتير.")
    except requests.RequestException:
        raise ScanError("الاتصال بالمصدر اتعطّل أو انتهت مهلته.") from None


def category_page(session, url):
    data, url, _ = get_source(session, url, HTML_LIMIT)
    page = BeautifulSoup(data, "html.parser", from_encoding="utf-8")
    posts = {}
    for anchor in page.select("#grid .entry-title a[href]"):
        link = source_url(url, anchor["href"])
        if link:
            posts[link] = anchor.get_text(" ", strip=True)
    if not posts:
        raise ScanError("ملقيتش إعلانات في صفحة التصنيف.")
    next_link = page.select_one(".pagination a.next[href], .nav-links a.next.page-numbers[href]")
    next_url = source_url(url, next_link["href"]) if next_link else None
    if next_url and not unquote(urlsplit(next_url).path).startswith(CATEGORY_PATH + "page/"):
        next_url = None
    return posts, next_url


def article_images(session, url):
    data, url, _ = get_source(session, url, HTML_LIMIT)
    page = BeautifulSoup(data, "html.parser", from_encoding="utf-8")
    root = page.select_one("main .mg-blog-post-box, main article.type-post")
    if not root:
        raise ScanError("ملقيتش محتوى الإعلان في صفحة المناقصة.")

    images = {}
    for image in root.select("img.single-featured-image, img.wp-post-image, .entry-content img, .wp-block-image img, img.alignnone, img.aligncenter"):
        link = source_url(url, image.get("data-src") or image.get("src"))
        if link and unquote(urlsplit(link).path).startswith("/wp-content/uploads/"):
            images[link] = None
    if not images:
        meta = page.find("meta", property="og:image")
        link = source_url(url, meta.get("content")) if meta else None
        if link and unquote(urlsplit(link).path).startswith("/wp-content/uploads/"):
            images[link] = None
    if not images:
        raise ScanError("ملقيتش صورة إعلان في الصفحة.")
    date = page.select_one('meta[property="article:published_time"], meta[property="og:article:published_time"]')
    return list(images), date.get("content") if date else None


class OCRChain:
    def __init__(self, credentials, structured):
        self.credentials = credentials
        self.structured = structured
        self.active = 0
        self.blocked = set()
        self.retry_at = {}
        self.errors = {}
        self.models = [
            GEMINI_STRUCTURED_MODEL if structured and provider == "gemini" else PROVIDERS[provider].model
            for provider, _ in credentials
        ]

    def ready(self, index):
        return index not in self.blocked and monotonic() >= self.retry_at.get(index, 0)

    def read_image(self, session, image, mime_type):
        order = [self.active, *[index for index in range(len(self.credentials)) if index != self.active]]
        previous_error = None
        for index in order:
            if not self.ready(index):
                continue
            provider, key = self.credentials[index]
            if previous_error is not None:
                yield {
                    "type": "failover",
                    "provider": PROVIDERS[provider].label,
                    "position": index + 1,
                    "reason": str(previous_error),
                }
                sleep(IMAGE_PAUSE_SECONDS)
            try:
                if self.structured:
                    result = extract_opportunities(
                        session, key, image, mime_type, provider=provider, model=self.models[index],
                        model_fallback=len(self.credentials) == 1,
                    )
                    self.models[index] = result["ocr_model"]
                    result["status"] = "ok" if result["opportunities"] else "no_opportunities"
                else:
                    text = recognize(session, provider, key, image, mime_type)
                    result = {"text": text, "status": "ok" if text else "no_text"}
            except ScanError as error:
                previous_error = self.errors[index] = error
                if isinstance(error, StopScan):
                    self.blocked.add(index)
                elif isinstance(error, TemporaryProviderError):
                    delay = max(error.retry_after, 10 if len(self.credentials) > 1 else 0)
                    if delay:
                        self.retry_at[index] = monotonic() + delay
                continue

            self.active = index
            self.errors.pop(index, None)
            return dict(result, ocr_provider=provider, ocr_model=self.models[index], ocr_route=index + 1)

        if len(self.credentials) == 1 and previous_error is not None:
            raise previous_error
        details = " / ".join(
            f"{index + 1}. {error}" for index, error in self.errors.items()
        )
        if not any(self.ready(index) for index in order):
            raise StopScan(f"كل المزوّدين المضافين غير متاحين حاليًا. {details}".strip())
        raise ScanError(f"المزوّدون ما قدروش يكمّلوا فحص الصورة. {details}".strip())


def scan(api_key, start_page, page_count, provider="google_cloud_vision", mode="raw", fallbacks=()):
    structured = mode == "structured"
    chain = OCRChain([(provider, api_key), *fallbacks], structured)
    url = CATEGORY_URL if start_page == 1 else f"{CATEGORY_URL}page/{start_page}/"
    posts = {}
    visited = set()
    scanned_images = {}
    previous_image = False
    yield {
        "type": "start",
        "source": CATEGORY_URL,
        "ocr_provider": provider,
        "ocr_model": chain.models[0],
        "mode": mode,
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "start_page": start_page,
        "pages_requested": page_count,
    }

    with requests.Session() as source, requests.Session() as ocr_session:
        source.headers["User-Agent"] = "HotInformationOCR/1.0"
        for _ in range(page_count):
            if not url or url in visited:
                break
            try:
                current_posts, next_url = category_page(source, url)
            except StopScan as error:
                yield {"type": "fatal", "message": str(error)}
                return
            except ScanError as error:
                yield {"type": "warning", "message": str(error), "url": url}
                break
            visited.add(url)
            posts.update(current_posts)
            url = next_url
            sleep(0.25)

        yield {"type": "discovered", "pages": len(visited), "total": len(posts)}
        for index, (article_url, title) in enumerate(posts.items(), 1):
            yield {"type": "progress", "current": index, "title": title}
            entry = {"title": title, "article_url": article_url, "published_at": None, "image_url": None}
            if not structured:
                entry["text"] = None
            try:
                images, entry["published_at"] = article_images(source, article_url)
            except StopScan as error:
                yield {"type": "fatal", "message": str(error)}
                return
            except ScanError as error:
                yield {"type": "result", "result": dict(entry, status="error", error=str(error))}
                continue

            for image_url in images:
                entry["image_url"] = image_url
                try:
                    if image_url not in scanned_images:
                        if previous_image:
                            sleep(IMAGE_PAUSE_SECONDS)
                        previous_image = True
                        image, _, mime_type = get_source(source, image_url, IMAGE_LIMIT, image=True)
                        scanned_images[image_url] = yield from chain.read_image(ocr_session, image, mime_type)
                    result = dict(entry, **scanned_images[image_url])
                    if structured:
                        result["opportunities"] = [
                            dict(opportunity, import_row={
                                **opportunity["import_row"],
                                SOURCE_COLUMN: image_url,
                                AGGREGATOR_COLUMN: article_url,
                            })
                            for opportunity in result["opportunities"]
                        ]
                    yield {"type": "result", "result": result}
                except StopScan as error:
                    yield {"type": "result", "result": dict(entry, status="error", error=str(error))}
                    yield {"type": "fatal", "message": str(error)}
                    return
                except ScanError as error:
                    yield {"type": "result", "result": dict(entry, status="error", error=str(error))}
        yield {"type": "done"}

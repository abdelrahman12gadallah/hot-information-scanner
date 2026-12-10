import re
from datetime import datetime, timezone
from time import monotonic, sleep
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup

from ocr import (
    GEMINI_STRUCTURED_MODEL, IMAGE_PAUSE_SECONDS, PROVIDERS, STRUCTURED_PROVIDERS, ScanError, StopScan,
    TemporaryProviderError, extract_opportunities, recognize,
)
from tender_import import with_image_source
from tender_scope import MIXED, Listing, classify_listing, has_auction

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
    cards = page.select("#grid .entry-title a[href]")
    if not cards:
        raise ScanError("ملقيتش إعلانات في صفحة التصنيف.")
    for anchor in cards:
        link = source_url(url, anchor["href"])
        if not link:
            continue
        title = anchor.get_text(" ", strip=True)
        card = anchor.find_parent("article") or anchor.find_parent(class_="mg-blog-post-box")
        summary = [node.get_text(" ", strip=True) for node in card.select("p, .entry-summary")] if card else []
        scope = classify_listing(title, *summary)
        slug = unquote(urlsplit(link).path).replace("-", " ")
        if scope and (scope == MIXED or not has_auction(slug)):
            posts[link] = Listing(title, scope)
    next_link = page.select_one(".pagination a.next[href], .nav-links a.next.page-numbers[href]")
    next_url = source_url(url, next_link["href"]) if next_link else None
    if next_url:
        path = unquote(urlsplit(url).path).rstrip("/")
        category_path = re.sub(r"/page/[0-9]+$", "", path)
        if not re.fullmatch(re.escape(category_path) + r"/page/[0-9]+/?", unquote(urlsplit(next_url).path)):
            next_url = None
    return posts, next_url


def article_images(session, url, scope):
    data, url, _ = get_source(session, url, HTML_LIMIT)
    page = BeautifulSoup(data, "html.parser", from_encoding="utf-8")
    root = page.select_one("main .mg-blog-post-box, main article.type-post")
    if not root:
        raise ScanError("ملقيتش محتوى الإعلان في صفحة المناقصة.")

    headings = [node.get_text(" ", strip=True) for node in root.select("h1, .entry-title, p, td, th")]
    if has_auction(*headings):
        if classify_listing(*headings) != MIXED:
            return [], None, None
        scope = MIXED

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
    return list(images), date.get("content") if date else None, scope


class OCRChain:
    def __init__(self, credentials, structured):
        self.credentials = credentials
        self.structured = structured
        self.supports_mixed = any(provider in STRUCTURED_PROVIDERS for provider, _ in credentials)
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

    def read_image(self, session, image, mime_type, *, mixed=False):
        order = [self.active, *[index for index in range(len(self.credentials)) if index != self.active]]
        if mixed:
            order = [index for index in order if self.credentials[index][0] in STRUCTURED_PROVIDERS]
        available = [index for index in order if index not in self.blocked]
        if available and not any(self.ready(index) for index in available):
            remaining = min(self.retry_at[index] for index in available) - monotonic()
            if 0 < remaining <= 10:
                sleep(remaining)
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
                if self.structured or mixed:
                    extraction = extract_opportunities(
                        session, key, image, mime_type, provider=provider, model=self.models[index],
                        model_fallback=len(self.credentials) == 1,
                    )
                    self.models[index] = extraction["ocr_model"]
                    if self.structured:
                        status = "partial" if extraction.get("issues") else "ok" if extraction["opportunities"] else "no_opportunities"
                        result = dict(extraction, status=status)
                    else:
                        text = "\n\n".join(operation["cell_text"] for operation in extraction["opportunities"])
                        issues = extraction.get("issues", [])
                        result = {"text": text, "issues": issues, "status": "partial" if issues else "ok" if text else "no_text"}
                else:
                    text = recognize(session, provider, key, image, mime_type, retry_transient=len(self.credentials) == 1)
                    if has_auction(text):
                        raise ScanError("النص المستخرج شمل جزء مزايدة. استخدم الاستخراج المنظّم لفصل العمليات.")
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
        if not any(index not in self.blocked for index in order):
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
        for index, (article_url, listing) in enumerate(posts.items(), 1):
            title = listing.title
            yield {"type": "progress", "current": index, "title": title}
            entry = {"title": title, "article_url": article_url, "published_at": None, "image_url": None}
            if not structured:
                entry["text"] = None
            try:
                images, entry["published_at"], scope = article_images(source, article_url, listing.scope)
            except StopScan as error:
                yield {"type": "fatal", "message": str(error)}
                return
            except ScanError as error:
                yield {"type": "result", "result": dict(entry, status="error", error=str(error))}
                continue
            if scope == MIXED and not chain.supports_mixed:
                continue

            for image_url in images:
                entry["image_url"] = image_url
                cache_key = (image_url, not structured and scope == MIXED)
                try:
                    if cache_key not in scanned_images:
                        if previous_image:
                            sleep(IMAGE_PAUSE_SECONDS)
                        previous_image = True
                        image, _, mime_type = get_source(source, image_url, IMAGE_LIMIT, image=True)
                        scanned_images[cache_key] = yield from chain.read_image(ocr_session, image, mime_type, mixed=scope == MIXED)
                    result = dict(entry, **scanned_images[cache_key])
                    if structured:
                        result["opportunities"] = [
                            dict(opportunity, import_row=with_image_source(opportunity["import_row"], image_url, article_url))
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

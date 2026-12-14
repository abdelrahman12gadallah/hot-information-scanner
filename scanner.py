import json
import re
from datetime import datetime, time, timedelta, timezone
from math import ceil
from time import monotonic, sleep
from urllib.parse import unquote, urlencode, urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

from amendments import merge_amendment_row, original_day, select_original
from notice_upload import upload_images
from organization_reference import organization_name_key
from ocr import (
    GEMINI_MODEL, GEMINI_STRUCTURED_MODEL, IMAGE_PAUSE_SECONDS, PROVIDERS, STRUCTURED_PROVIDERS, ScanError, StopScan,
    TemporaryProviderError, extract_opportunities, recognize,
)
from tender_import import with_image_source, with_upload_source
from tender_scope import MIXED, Listing, classify_listing, has_auction, scope_text

SOURCE = "https://hotinformation.news"
CATEGORY_PATH = "/category/مناقصات/"
CATEGORY_URL = requests.Request("GET", SOURCE + CATEGORY_PATH).prepare().url
SOURCE_TIMEZONE = ZoneInfo("Africa/Cairo")
DAY_POSTS_URL = f"{SOURCE}/wp-json/wp/v2/posts"
# WordPress groups auction notices under tenders and also publishes notices
# under supplier registration and exclusive requests.
NOTICE_CATEGORY_IDS = "27,28,93"
POSTS_PER_REQUEST = 100
MAX_PAGES = 5
MAX_START_PAGE = 100_000
SOURCE_HOSTS = {"hotinformation.news", "www.hotinformation.news"}
HTML_LIMIT = 3 * 1024 * 1024
IMAGE_LIMIT = 6 * 1024 * 1024
SCAN_RETRY_DELAYS = (6,)
RECHECK_RETRY_DELAYS = (10, 25)
MAX_COOLDOWN_WAIT_SECONDS = 90


class ScanCancelled(Exception):
    pass


class TemporarySourceError(ScanError):
    pass


class ScanSession(requests.Session):
    def __init__(self, cancelled):
        super().__init__()
        self.cancelled = cancelled

    def request(self, *args, **kwargs):
        if self.cancelled.is_set():
            raise ScanCancelled
        return super().request(*args, **kwargs)


def scan_wait(seconds, cancelled=None):
    if cancelled is None:
        sleep(seconds)
    elif cancelled.wait(seconds):
        raise ScanCancelled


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


SOURCE_FORMATS = {
    "html": ({"text/html", "application/xhtml+xml"}, "المصدر مش راجع بصفحة HTML."),
    "image": ({"image/jpeg", "image/png", "image/webp", "image/gif", "image/bmp", "image/tiff"}, "الرابط مش راجع بصورة بصيغة مدعومة."),
    "json": ({"application/json"}, "المصدر مش راجع ببيانات أرشيف التاريخ."),
}


def read_source(session, url, limit, kind):
    for delay in (1, 2, None):
        try:
            return read_source_once(session, url, limit, kind)
        except TemporarySourceError:
            if delay is None:
                raise
            scan_wait(delay, getattr(session, "cancelled", None))


def read_source_once(session, url, limit, kind):
    formats, format_error = SOURCE_FORMATS[kind]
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
                if response.status_code in {408, 500, 502, 503, 504}:
                    raise TemporarySourceError(f"المصدر رجّع خطأ HTTP {response.status_code}.")
                if not response.ok:
                    raise ScanError(f"المصدر رجّع خطأ HTTP {response.status_code}.")

                content_type = response.headers.get("Content-Type", "").partition(";")[0].lower()
                if content_type not in formats:
                    raise ScanError(format_error)

                data = bytearray()
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    data.extend(chunk)
                    if len(data) > limit:
                        raise ScanError("حجم الملف أكبر من الحد المسموح.")
                return bytes(data), url, content_type, response.headers

        raise ScanError("رابط المصدر فيه تحويلات كتير.")
    except requests.RequestException:
        raise TemporarySourceError("الاتصال بالمصدر اتعطّل أو انتهت مهلته.") from None


def get_source(session, url, limit, *, image=False):
    return read_source(session, url, limit, "image" if image else "html")[:3]


def notice_listing(link, title, summary, *, published_at=None):
    slug = unquote(urlsplit(link).path).replace("-", " ")
    headings = (title, *summary, slug)
    scope = MIXED if has_auction(*headings) else classify_listing(*headings)
    return Listing(title, scope or "unverified", published_at)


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
        posts[link] = notice_listing(link, title, summary)
    next_link = page.select_one(".pagination a.next[href], .nav-links a.next.page-numbers[href]")
    next_url = source_url(url, next_link["href"]) if next_link else None
    if next_url:
        path = unquote(urlsplit(url).path).rstrip("/")
        category_path = re.sub(r"/page/[0-9]+$", "", path)
        if not re.fullmatch(re.escape(category_path) + r"/page/[0-9]+/?", unquote(urlsplit(next_url).path)):
            next_url = None
    return posts, next_url


def posts_published_on(session, day, *, cancelled=None):
    # WordPress accepts these bounds in the site's local time. Filter the results again
    # because the end bound can include a post published at midnight the next day.
    params = {
        "categories": NOTICE_CATEGORY_IDS,
        "after": datetime.combine(day, time.min).isoformat(),
        "before": datetime.combine(day + timedelta(days=1), time.min).isoformat(),
        "per_page": POSTS_PER_REQUEST,
        "_fields": "date,link,title,excerpt",
    }
    posts = {}
    page, last_page = 1, 1
    while page <= last_page:
        url = f"{DAY_POSTS_URL}?{urlencode(dict(params, page=page))}"
        data, _, _, headers = read_source(session, url, HTML_LIMIT, "json")
        try:
            records = json.loads(data)
            total_pages = int(headers["X-WP-TotalPages"])
            if not isinstance(records, list) or total_pages < 0 or (not total_pages and records):
                raise ValueError
            for record in records:
                published = datetime.fromisoformat(record["date"])
                if published.tzinfo is None:
                    published = published.replace(tzinfo=SOURCE_TIMEZONE)
                else:
                    published = published.astimezone(SOURCE_TIMEZONE)
                if published.date() != day:
                    continue
                link = source_url(SOURCE, record["link"])
                if not link:
                    continue
                title = BeautifulSoup(record["title"]["rendered"], "html.parser").get_text(" ", strip=True)
                excerpt = BeautifulSoup(record["excerpt"]["rendered"], "html.parser").get_text(" ", strip=True)
                posts[link] = notice_listing(link, title, [excerpt], published_at=published.isoformat())
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ScanError("أرشيف التاريخ رجّع بيانات غير صالحة. جرّبي الفحص مرة تانية.") from None
        last_page = total_pages
        page += 1
        if page <= last_page:
            scan_wait(0.25, cancelled)
    return posts, page - 1


def archive_notices(posts):
    return [
        {"title": listing.title, "scope": listing.scope, "article_url": url, "published_at": listing.published_at}
        for url, listing in posts.items()
    ]


def upload_url(base, value):
    link = source_url(base, value)
    if link and unquote(urlsplit(link).path).startswith("/wp-content/uploads/"):
        return link
    return None


def read_article(session, url, scope, *, single_only=False):
    data, url, _ = get_source(session, url, HTML_LIMIT)
    page = BeautifulSoup(data, "html.parser", from_encoding="utf-8")
    if single_only and not page.select_one("body.single-post"):
        raise ScanError("الرابط مش صفحة إعلان واحدة. افتحي الإعلان نفسه وانسخي رابط الصفحة.")
    root = page.select_one("main .mg-blog-post-box, main article.type-post")
    if not root:
        raise ScanError("ملقيتش محتوى الإعلان في صفحة المناقصة.")

    headings = [node.get_text(" ", strip=True) for node in root.select("h1, .entry-title, p, td, th")]
    if has_auction(*headings):
        scope = MIXED

    attachments = {}
    for anchor in root.select(".entry-content a[href]"):
        link = upload_url(url, anchor["href"])
        if link and re.search(r"\.(?:jpe?g|png|webp|gif|bmp|tiff?)$", urlsplit(link).path, re.I):
            attachments[id(anchor)] = link

    images = {}
    for image in root.select("img.single-featured-image, img.wp-post-image, .entry-content img, .wp-block-image img, img.alignnone, img.aligncenter"):
        anchor = image.find_parent("a", href=True)
        link = attachments.pop(id(anchor), None) if anchor else None
        if not link:
            link = next((upload for attribute in ("data-lazy-src", "data-src", "src")
                         if (upload := upload_url(url, image.get(attribute)))), None)
        if link:
            images[link] = None
    for link in attachments.values():
        images[link] = None
    if not images:
        meta = page.find("meta", property="og:image")
        link = upload_url(url, meta.get("content")) if meta else None
        if link:
            images[link] = None
    if not images:
        raise ScanError("ملقيتش صورة إعلان في الصفحة.")
    date = page.select_one('meta[property="article:published_time"], meta[property="og:article:published_time"]')
    heading = root.select_one("h1, .entry-title")
    title = heading.get_text(" ", strip=True) if heading else ""
    return list(images), date.get("content") if date else None, scope, title


def article_images(session, url, scope):
    return read_article(session, url, scope)[:3]


class OCRChain:
    def __init__(self, credentials, structured, *, cancelled=None, retry_delays=SCAN_RETRY_DELAYS):
        self.credentials = credentials
        self.structured = structured
        self.cancelled = cancelled
        self.retry_delays = retry_delays
        self.supports_mixed = any(provider in STRUCTURED_PROVIDERS for provider, _ in credentials)
        self.active = 0
        self.blocked = set()
        self.retry_at = {}
        self.errors = {}

    def model_for(self, index, *, structured, alternate=False):
        provider, _ = self.credentials[index]
        if provider == "gemini" and structured:
            return GEMINI_MODEL if alternate else GEMINI_STRUCTURED_MODEL
        return PROVIDERS[provider].model

    def read_route(self, session, index, image, mime_type, mixed, use_alternate_model):
        provider, key = self.credentials[index]
        structured = self.structured or mixed
        model = self.model_for(index, structured=structured, alternate=use_alternate_model)
        if structured:
            extraction = extract_opportunities(
                session, key, image, mime_type, provider=provider, model=model,
                wait=lambda seconds: scan_wait(seconds, self.cancelled),
            )
            model = extraction["ocr_model"]
            issues = extraction.get("issues", [])
            if self.structured:
                status = "partial" if issues else "ok" if extraction["opportunities"] else "no_opportunities"
                result = dict(extraction, status=status)
            else:
                text = "\n\n".join(operation["cell_text"] for operation in extraction["opportunities"])
                result = {"text": text, "issues": issues, "status": "partial" if issues else "ok" if text else "no_text"}
        else:
            text = recognize(session, provider, key, image, mime_type)
            if has_auction(text):
                raise ScanError("النص المستخرج شمل جزء مزايدة. استخدم الاستخراج المنظّم لفصل العمليات.")
            if not text:
                raise ScanError("الصورة ما اتقرتش. راجعها أو جرّب مزوّد تاني.")
            if not classify_listing(text):
                raise ScanError("نوع العملية مش واضح في النص. راجع الصورة أو استخدم الاستخراج المنظّم.")
            result = {"text": text, "status": "ok"}
        return dict(result, ocr_provider=provider, ocr_model=model, ocr_route=index + 1)

    def read_image(self, session, image, mime_type, *, mixed=False):
        order = [self.active, *[index for index in range(len(self.credentials)) if index != self.active]]
        if mixed:
            order = [index for index in order if self.credentials[index][0] in STRUCTURED_PROVIDERS]
        pending = dict.fromkeys((index for index in order if index not in self.blocked), 0)
        previous_route = None
        previous_error = None
        while pending:
            now = monotonic()
            index = min(pending, key=lambda index: max(0, self.retry_at.get(index, 0) - now))
            remaining = self.retry_at.get(index, 0) - now
            if remaining > MAX_COOLDOWN_WAIT_SECONDS:
                break
            if remaining > 0:
                yield {"type": "provider_wait", "seconds": ceil(remaining), "reason": str(self.errors[index])}
                scan_wait(remaining, self.cancelled)
            provider, _ = self.credentials[index]
            if previous_route is not None and index != previous_route:
                yield {"type": "failover", "provider": PROVIDERS[provider].label,
                       "position": index + 1, "reason": str(previous_error)}
                if remaining <= 0:
                    scan_wait(IMAGE_PAUSE_SECONDS, self.cancelled)
            attempt = pending.pop(index)
            previous_route = index
            try:
                result = self.read_route(session, index, image, mime_type, mixed, use_alternate_model=attempt % 2 == 1)
            except ScanError as error:
                previous_error = self.errors[index] = error
                if isinstance(error, StopScan):
                    self.blocked.add(index)
                elif isinstance(error, TemporaryProviderError):
                    delay = self.retry_delays[min(attempt, len(self.retry_delays) - 1)]
                    self.retry_at[index] = monotonic() + max(error.retry_after, delay)
                    if attempt < len(self.retry_delays):
                        pending[index] = attempt + 1
                continue
            self.active = index
            self.errors.pop(index, None)
            self.retry_at.pop(index, None)
            return result

        if len(order) == 1 and order[0] in self.errors:
            raise self.errors[order[0]]
        details = " / ".join(f"{index + 1}. {self.errors[index]}" for index in order if index in self.errors)
        if not any(index not in self.blocked for index in order):
            raise StopScan(f"كل المزوّدين المضافين غير متاحين حاليًا. {details}".strip())
        raise ScanError(f"المزوّدون ما قدروش يكمّلوا فحص الصورة. {details}".strip())


def scan_uploaded_notice(source, session, chain, upload, cancelled):
    yield {"type": "discovered", "pages": 0, "total": 1}
    yield {"type": "progress", "current": 1, "title": upload.filename}
    images = upload_images(upload)
    history = {}
    try:
        for index, (page, image, mime_type) in enumerate(images):
            if cancelled is not None and cancelled.is_set():
                raise ScanCancelled
            if index:
                scan_wait(IMAGE_PAUSE_SECONDS, cancelled)
            entry = {"title": f"{upload.filename} · صفحة {page}" if page else upload.filename,
                     "article_url": None, "published_at": None, "image_url": None, "source_page": page}
            try:
                if isinstance(image, ScanError):
                    raise image
                extraction = yield from chain.read_image(
                    session, image, mime_type, mixed=not chain.structured and chain.supports_mixed,
                )
                if chain.structured:
                    extraction = attach_result_sources(extraction, entry, upload)
                    extraction = yield from enrich_amendments(source, session, chain, dict(entry, **extraction), history)
                yield {"type": "result", "result": dict(entry, **extraction)}
            except StopScan as error:
                yield {"type": "result", "result": dict(entry, status="error", error=str(error))}
                yield {"type": "fatal", "message": str(error)}
                return
            except ScanError as error:
                yield {"type": "result", "result": dict(entry, status="error", error=str(error))}
    finally:
        images.close()
    yield {"type": "done"}


def attach_result_sources(extraction, entry, upload=None):
    rows = []
    for opportunity in extraction["opportunities"]:
        row = opportunity["import_row"]
        if upload is not None:
            row = with_upload_source(row, upload.filename, entry["source_page"])
        else:
            row = with_image_source(row, entry["image_url"], entry["article_url"])
        rows.append(dict(opportunity, import_row=row))
    return dict(extraction, opportunities=rows)


def original_candidates(source, item, result, history, cancelled):
    row = item["import_row"]
    current_url = result.get("article_url")
    printed = row.get("Tender URL", "")
    direct = source_url(SOURCE, printed) if printed.startswith(("http://", "https://")) else None
    if direct and direct != current_url:
        return [direct], True
    original = original_day(item)
    if original is None:
        return [], False
    current = result.get("published_at")
    if current and original.isoformat() > current[:10]:
        return [], False
    if original not in history:
        history[original], _ = posts_published_on(source, original, cancelled=cancelled)
    issuer_aliases = {
        organization_name_key(name)
        for value in (result.get("title"), row.get("Organization (Arabic)"), row.get("Organization"))
        if value
        for name in re.split(r"\s+[–—-]\s+", value)
    }
    matches = [
        url for url, listing in history[original].items()
        if url != current_url and organization_name_key(listing.title) in issuer_aliases
    ]
    return (matches if len(matches) <= 3 else []), False


def read_original_rows(source, session, chain, url, history):
    if url in history:
        return history[url]
    images, _, _, _ = read_article(source, url, "unverified", single_only=True)
    original_chain = OCRChain(chain.credentials, True, cancelled=chain.cancelled, retry_delays=chain.retry_delays)
    rows = []
    for image_url in images:
        scan_wait(IMAGE_PAUSE_SECONDS, chain.cancelled)
        image, _, mime_type = get_source(source, image_url, IMAGE_LIMIT, image=True)
        extracted = yield from original_chain.read_image(session, image, mime_type)
        for item in extracted.get("opportunities", []):
            if not item.get("amendment"):
                rows.append(with_image_source(item["import_row"], image_url, url))
    history[url] = rows
    return rows


def enrich_amendments(source, session, chain, result, history):
    opportunities = []
    for item in result["opportunities"]:
        if not item.get("amendment"):
            opportunities.append(item)
            continue
        note = "الإعلان الأصلي مش متطابق بشكل كفاية. الملف هيعرض بيانات التحديث الحالية."
        try:
            urls, direct = original_candidates(source, item, result, history, chain.cancelled)
            candidates = []
            for url in urls:
                candidates.extend((yield from read_original_rows(source, session, chain, url, history)))
            original = select_original(item["import_row"], candidates, direct_link=direct)
        except ScanError:
            original = None
            note = "تعذّر قراءة الإعلان الأصلي. الملف هيعرض بيانات التحديث الحالية."
        if original is None:
            opportunities.append(dict(item, amendment_source_note=note))
            continue
        row = merge_amendment_row(original, item["import_row"], language_stated=item.get("amendment_language_stated", False))
        opportunities.append(dict(item, amendment_row=row))
    return dict(result, opportunities=opportunities)


def opportunity_identity(opportunity):
    row = opportunity["import_row"]
    title = row.get("Title (Arabic)") or row.get("Tender Title(required)") or opportunity["title"]
    reference = re.search(r"(?:^|\|)\s*Tender or Operation Reference:\s*([^|]+)", row.get("Description", ""), re.I)
    return " ".join(re.findall(r"\w+", scope_text(title))), scope_text(reference[1].strip()) if reference else ""


def reconcile_retry(previous, result):
    if previous["status"] != "partial":
        return result
    if result["status"] == "error":
        return dict(previous, issues=[*previous.get("issues", []), result["error"]])
    old = previous.get("opportunities", [])
    if not old:
        if previous.get("text") and not result.get("text"):
            return dict(previous, issues=[*previous.get("issues", []), "المحاولة الجديدة ما أكدتش النص اللي اتقرأ أول مرة."])
        return result
    known = {opportunity_identity(item) for item in old}
    reread = {opportunity_identity(item): item for item in result.get("opportunities", [])}
    omitted = known - reread.keys()
    # Keep verified rows in their original order and only append distinct rows from the retry.
    reconciled = []
    for item in old:
        retried = reread.get(opportunity_identity(item), {})
        if not item.get("amendment_row") and retried.get("amendment_row"):
            item = dict(item, amendment_row=retried["amendment_row"])
            item.pop("amendment_source_note", None)
        reconciled.append(item)
    result["opportunities"] = [*reconciled, *(item for key, item in reread.items() if key not in known)]
    if omitted:
        result["status"] = "partial"
        result["issues"] = [*result.get("issues", []),
                            "المحاولة الجديدة ما أكدتْش كل العمليات المقروءة قبل كده، فاحتفظنا بيها. راجعي الصورة."]
    return result


def retry_inputs(session, target, upload):
    entry = {key: target.get(key) for key in ("title", "article_url", "published_at", "image_url")}
    if upload is not None:
        for page, image, mime_type in upload_images(upload, only_pages={target.get("source_page")}):
            yield dict(entry, source_page=page), image, mime_type
        return
    if entry["image_url"]:
        yield entry, None, None
        return
    images, article_date, _, title = read_article(session, entry["article_url"], "unverified", single_only=True)
    for image_url in images:
        yield dict(entry, image_url=image_url, published_at=entry["published_at"] or article_date,
                   title=title or entry["title"]), None, None


def retry_scan(credentials, mode, targets, upload, cancelled):
    chain = OCRChain(credentials, mode == "structured", cancelled=cancelled, retry_delays=RECHECK_RETRY_DELAYS)
    reread = {}
    history = {}
    previous_request = False
    with ScanSession(cancelled) as source, ScanSession(cancelled) as provider:
        source.headers["User-Agent"] = "HotInformationOCR/1.0"
        for index, (target_id, target) in enumerate(targets, 1):
            if cancelled.is_set():
                return
            yield {"type": "retry_progress", "current": index, "total": len(targets), "title": target["title"]}
            results = []
            stopped = None
            try:
                for entry, image, mime_type in retry_inputs(source, target, upload):
                    if stopped:
                        results.append(dict(entry, status="error", error=stopped))
                        continue
                    if cancelled.is_set():
                        return
                    try:
                        if isinstance(image, ScanError):
                            raise image
                        image_key = entry["image_url"] if upload is None else entry["source_page"]
                        if image_key not in reread:
                            if previous_request:
                                scan_wait(IMAGE_PAUSE_SECONDS, cancelled)
                            previous_request = True
                            if image is None:
                                image, _, mime_type = get_source(source, entry["image_url"], IMAGE_LIMIT, image=True)
                            reread[image_key] = yield from chain.read_image(
                                provider, image, mime_type, mixed=not chain.structured and chain.supports_mixed,
                            )
                        data = reread[image_key]
                        if chain.structured:
                            data = attach_result_sources(data, entry, upload)
                            data = yield from enrich_amendments(source, provider, chain, dict(entry, **data), history)
                        results.append(reconcile_retry(target, dict(entry, **data)))
                    except ScanError as error:
                        if isinstance(error, StopScan):
                            stopped = str(error)
                        results.append(reconcile_retry(target, dict(entry, status="error", error=str(error))))
            except ScanError as error:
                if isinstance(error, StopScan):
                    stopped = str(error)
                results.append(dict(target, error=str(error)))
            if results:
                yield {"type": "retry_result", "target_id": target_id, "results": results}
            if stopped:
                yield {"type": "fatal", "message": stopped}
                return
    yield {"type": "done"}


def scan(api_key, start_page, page_count, provider="google_cloud_vision", mode="raw", fallbacks=(), *,
         publication_date=None, notice_url=None, direct_url=None, upload=None, cancelled=None):
    structured = mode == "structured"
    chain = OCRChain([(provider, api_key), *fallbacks], structured, cancelled=cancelled)
    scanned_images = {}
    history = {}
    previous_image = False
    if upload is not None:
        selection = {"upload_name": upload.filename}
    elif direct_url:
        selection = {"direct_url": direct_url}
    elif publication_date:
        selection = {"publication_date": publication_date.isoformat()}
    else:
        selection = {"start_page": start_page, "pages_requested": page_count}
    if notice_url is not None:
        selection["notice_url"] = notice_url
    yield {
        "type": "start",
        "source": direct_url or (None if upload is not None else CATEGORY_URL),
        "ocr_provider": provider,
        "ocr_model": chain.model_for(0, structured=structured),
        "mode": mode,
        "can_stop": cancelled is not None,
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **selection,
    }

    source_session = requests.Session() if cancelled is None else ScanSession(cancelled)
    provider_session = requests.Session() if cancelled is None else ScanSession(cancelled)
    with source_session as source, provider_session as ocr_session:
        source.headers["User-Agent"] = "HotInformationOCR/1.0"
        notices = None
        if upload is not None:
            yield from scan_uploaded_notice(source, ocr_session, chain, upload, cancelled)
            return
        if direct_url:
            posts = {direct_url: Listing("الإعلان من الرابط", "unverified")}
            pages_scanned = 1
        elif publication_date:
            try:
                posts, pages_scanned = posts_published_on(source, publication_date, cancelled=cancelled)
            except ScanError as error:
                yield {"type": "fatal", "message": str(error)}
                return
            notices = archive_notices(posts)
            if notice_url is not None:
                if notice_url not in posts:
                    yield {"type": "fatal", "message": "الإعلان المختار مش موجود في أرشيف تاريخ النشر ده. اختاري إعلان من قائمة اليوم."}
                    return
                posts = {notice_url: posts[notice_url]}
        else:
            posts, visited = {}, set()
            url = CATEGORY_URL if start_page == 1 else f"{CATEGORY_URL}page/{start_page}/"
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
                scan_wait(0.25, cancelled)
            pages_scanned = len(visited)

        discovered = {"type": "discovered", "pages": pages_scanned, "total": len(posts)}
        if notices is not None:
            discovered["notices"] = notices
        yield discovered
        for index, (article_url, listing) in enumerate(posts.items(), 1):
            title = listing.title
            yield {"type": "progress", "current": index, "title": title}
            entry = {"title": title, "article_url": article_url, "published_at": listing.published_at, "image_url": None}
            if not structured:
                entry["text"] = None
            try:
                if direct_url:
                    images, article_date, _, article_title = read_article(source, article_url, listing.scope, single_only=True)
                    if article_date:
                        try:
                            published = datetime.fromisoformat(article_date)
                        except ValueError:
                            article_date = None
                        else:
                            if published.tzinfo is None:
                                published = published.replace(tzinfo=SOURCE_TIMEZONE)
                            article_date = published.astimezone(SOURCE_TIMEZONE).isoformat()
                    entry["title"] = article_title or title
                else:
                    images, article_date, _ = article_images(source, article_url, listing.scope)
                entry["published_at"] = listing.published_at or article_date
            except StopScan as error:
                yield {"type": "result", "result": dict(entry, status="error", error=str(error))}
                yield {"type": "fatal", "message": str(error)}
                return
            except ScanError as error:
                yield {"type": "result", "result": dict(entry, status="error", error=str(error))}
                continue
            # Capable providers classify each image, including those with misleading headlines.
            separate_processes = not structured and chain.supports_mixed
            for image_url in images:
                entry["image_url"] = image_url
                try:
                    if image_url not in scanned_images:
                        if previous_image:
                            scan_wait(IMAGE_PAUSE_SECONDS, cancelled)
                        previous_image = True
                        image, _, mime_type = get_source(source, image_url, IMAGE_LIMIT, image=True)
                        scanned_images[image_url] = yield from chain.read_image(
                            ocr_session, image, mime_type, mixed=separate_processes,
                        )
                    result = dict(entry, **scanned_images[image_url])
                    if structured:
                        result = attach_result_sources(result, entry)
                        result = yield from enrich_amendments(source, ocr_session, chain, result, history)
                    yield {"type": "result", "result": result}
                except StopScan as error:
                    yield {"type": "result", "result": dict(entry, status="error", error=str(error))}
                    yield {"type": "fatal", "message": str(error)}
                    return
                except ScanError as error:
                    yield {"type": "result", "result": dict(entry, status="error", error=str(error))}
        yield {"type": "done"}

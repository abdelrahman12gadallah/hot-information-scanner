import ipaddress
import json
import os
import re
import socket
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from time import monotonic
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup
from urllib3 import HTTPSConnectionPool
from urllib3.exceptions import HTTPError

from organization_reference import organization_name_key

LINK_COLUMN = "Organization Link (if exists)"
PUBLISHER_DOMAINS = {
    "hotinformation.news", "etenders.gov.eg",
    "gcsbudgeting.digitalegypt.gov.eg", "gcsbudeting.digitalegypt.gov.eg",
}
HOSTNAME = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\Z")
DIRECTORY_OVERRIDES = {
    "Alexandria Water Company": {
        "website": "https://www.alexwater.com.eg/",
        "tenders": "https://www.alexwater.com.eg/2016/tender",
        "aliases": ("شركة مياه الشرب بالإسكندرية", "شركة مياه الإسكندرية", "شركة مياه شرب الإسكندرية"),
        "parent": "Holding Company for Water and Wastewater",
    },
    "Holding Company for Water and Wastewater": {"website": "https://www.hcww.com.eg/"},
    "General Authority for the Suez Canal Economic Zone": {"tenders": "https://sczone.eg/tenders/"},
    # The supplied Giza Governorate domain is not the Educational Buildings Authority's site.
    "General Authority for Educational Buildings": {"website": ""},
}


def load_directory():
    records = json.loads(Path(__file__).with_name("organization_directory.json").read_text(encoding="utf-8"))
    directory = {}
    names = defaultdict(set)
    for record in records:
        name = record["name"]
        directory[name] = {**record, **DIRECTORY_OVERRIDES.get(name, {})}
        for spelling in (name, directory[name].get("arabic_name", ""), *directory[name].get("aliases", ())):
            key = organization_name_key(spelling)
            if key:
                names[key].add(name)
    return directory, names


DIRECTORY, ORGANIZATION_NAMES = load_directory()


def issuer_name(arabic_name, english_name):
    arabic = ORGANIZATION_NAMES.get(organization_name_key(arabic_name or ""), set())
    english = ORGANIZATION_NAMES.get(organization_name_key(english_name or ""), set())
    matches = arabic & english if arabic and english else arabic or english
    return next(iter(matches)) if len(matches) == 1 else None


def website_url(value):
    value = (value or "").strip()
    if not value or len(value) > 2048 or re.search(r"[\\\s\x00-\x1f\x7f]", value):
        return ""
    if "://" not in value:
        value = "https://" + value
    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    host = parsed.hostname or ""
    domain = host.removeprefix("www.")
    if (parsed.scheme not in ("http", "https") or parsed.netloc.casefold() != host
            or not HOSTNAME.fullmatch(host) or domain in PUBLISHER_DOMAINS
            or host.endswith((".localhost", ".local", ".internal", ".test", ".example", ".invalid"))):
        return ""
    return urlunsplit((parsed.scheme, host, parsed.path or "/", parsed.query, ""))


def website_domain(url):
    return urlsplit(url).netloc.removeprefix("www.")


def public_addresses(host):
    try:
        addresses = list(dict.fromkeys(address[4][0] for address in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)))
        if all(ipaddress.ip_address(address).is_global for address in addresses):
            return addresses
    except (OSError, ValueError):
        pass
    return []


@lru_cache(maxsize=4096)
def checked_website(url, interval):
    """Return a reachable website. Recheck results, including failures, every ten minutes."""
    domain = website_domain(url)
    ca_bundle = os.getenv("REQUESTS_CA_BUNDLE") or os.getenv("CURL_CA_BUNDLE") or True
    with requests.Session() as session:
        session.trust_env = False
        session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; TenderScanner/1.0)", "Accept": "text/html,application/xhtml+xml"})
        try:
            for _ in range(3):
                proxies = requests.utils.get_environ_proxies(url)
                if not proxies and not public_addresses(urlsplit(url).hostname):
                    return ""
                with session.get(url, allow_redirects=False, stream=True, timeout=(2, 3),
                                 proxies=proxies, verify=ca_bundle) as response:
                    if response.is_redirect:
                        url = website_url(urljoin(url, response.headers["Location"]))
                        if not url or website_domain(url) != domain:
                            return ""
                        continue
                    if response.status_code != 200:
                        return ""
                    first_chunk = next(response.iter_content(chunk_size=4096), b"")
                    if not first_chunk or re.search(rb"<title[^>]*>\s*(?:404\b|page not found|access denied|just a moment)", first_chunk, re.I):
                        return ""
                    return url
        except (requests.RequestException, OSError, ValueError):
            return ""
    return ""


@lru_cache(maxsize=1024)
def checked_printed_website(url, issuer_keys, interval):
    """Verify an unlisted host against its homepage identity through a pinned public address."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not issuer_keys:
        return ""
    addresses = public_addresses(parsed.hostname)
    if not addresses:
        return ""
    ca_bundle = os.getenv("REQUESTS_CA_BUNDLE") or os.getenv("CURL_CA_BUNDLE") or requests.certs.where()
    with HTTPSConnectionPool(addresses[0], server_hostname=parsed.hostname, assert_hostname=parsed.hostname,
                             cert_reqs="CERT_REQUIRED", ca_certs=ca_bundle, timeout=3, retries=False,
                             headers={"Host": parsed.hostname, "Accept": "text/html"}) as pool:
        try:
            home = pool.request("GET", "/", redirect=False, preload_content=False)
            try:
                if home.status != 200:
                    return ""
                doc = BeautifulSoup(home.read(65536), "html.parser")
            finally:
                home.close()
            meta = doc.select_one('meta[property="og:site_name"]')
            names = [meta.get("content") or ""] if meta else []
            if doc.title:
                names.extend(re.split(r"\s+[|–—-]\s+", doc.title.get_text(" ", strip=True)))
            if not any(organization_name_key(name) in issuer_keys for name in names):
                return ""
            if parsed.path == "/" and not parsed.query:
                return url
            target = urlunsplit(("", "", parsed.path, parsed.query, ""))
            response = pool.request("GET", target, redirect=False, preload_content=False)
            try:
                return url if response.status == 200 and response.read(512) else ""
            finally:
                response.close()
        except (HTTPError, OSError, ValueError):
            return ""


def enrich_organization(row):
    name = issuer_name(row.get("Organization (Arabic)"), row.get("Organization"))
    record = DIRECTORY.get(name, {})
    if name:
        row["Organization"] = name
        if record.get("arabic_name"):
            row["Organization (Arabic)"] = record["arabic_name"]
    parent = DIRECTORY.get(record.get("parent"), {})
    homepage = website_url(record.get("website"))
    parent_site = website_url(parent.get("website"))
    printed = website_url(row.get(LINK_COLUMN))
    # A generic link in a notice does not establish ownership of that domain.
    same_issuer = homepage and printed and website_domain(homepage) == website_domain(printed)
    candidates = (website_url(record.get("tenders")), printed if same_issuer else "", homepage)
    interval = int(monotonic() // 600)
    row[LINK_COLUMN] = ""
    for url in dict.fromkeys(candidates):
        if url and (reachable := checked_website(url, interval)):
            row[LINK_COLUMN] = reachable
            return
    if printed and not same_issuer and website_domain(printed) != website_domain(parent_site):
        issuer_keys = tuple(sorted({
            key for candidate in (row.get("Organization"), row.get("Organization (Arabic)"), *record.get("aliases", ()))
            if (key := organization_name_key(candidate or ""))
        }))
        if reachable := checked_printed_website(printed, issuer_keys, interval):
            row[LINK_COLUMN] = reachable
            return
    if parent_site:
        row[LINK_COLUMN] = checked_website(parent_site, interval)

import json
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import scrapy
from scrapy.exceptions import CloseSpider
from scrapy_playwright.page import PageMethod

from uk_jobs.items import UkJobItem

# Paste the full job-listing page URLs inside this list (one URL per line).
TARGET_URLS = [
    "https://irishtalents.com/jobs?q=data+engineer&outlook=likely&outlook=possible&sort=recent",  # 1st listing URL
    "https://irishtalents.com/jobs?q=data+analyst&outlook=likely&outlook=possible&sort=recent",  # 2nd listing URL
]

# Listing card selectors (from the supplied HTML):
#   <h3 title="Senior AI Data Engineer" class="line-clamp-2 ...">
#     <a href="/jobs/senior-ai-data-engineer-5c739c0b">Senior AI Data Engineer</a>
#   </h3>
LISTING_CARD_SELECTOR = "h3.line-clamp-2"
LISTING_WAIT_SELECTOR = "h3.line-clamp-2 a[href]"

# Job detail selectors (from the supplied HTML):
#   <dd class="mt-0.5 flex items-center gap-1.5 font-medium text-foreground">
#     <svg class="lucide lucide-calendar-days ...">...</svg>
#     <time datetime="2026-12-21T16:03:13.000Z" class="tabular-nums">21 December 2026</time>
#   </dd>
DETAIL_DATE_SELECTOR = "dd:has(svg.lucide-calendar-days) time::attr(datetime)"
DETAIL_WAIT_SELECTOR = "dd:has(svg.lucide-calendar-days) time[datetime]"

# Project files live two levels above this spider package.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
SEEN_JOBS_FILE = PROJECT_ROOT / "seen_jobs.json"

PAGE_TIMEOUT_MS = 60_000
LISTING_WAIT_TIMEOUT_MS = 25_000
DETAIL_WAIT_TIMEOUT_MS = 30_000


def _clean_text(value):
    return " ".join((value or "").split())


def is_valid_http_url(url):
    if not isinstance(url, str):
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def extract_listing_jobs(response):
    """Return de-duplicated {title, link} cards from a listing-page response."""
    jobs = []
    seen_links = set()

    for card in response.css(LISTING_CARD_SELECTOR):
        anchor = card.css("a[href]")
        if not anchor:
            continue

        href = (anchor[0].attrib.get("href") or "").strip()
        card_title = _clean_text(card.attrib.get("title"))
        anchor_text = _clean_text(" ".join(anchor.css("::text").getall()))
        title = card_title or anchor_text

        if not href or not title:
            continue

        link = response.urljoin(href)
        if link in seen_links:
            continue

        seen_links.add(link)
        jobs.append({"title": title, "link": link})

    return jobs


def parse_published_date(raw_value):
    """Convert the <time datetime="..."> value to an ISO date (YYYY-MM-DD)."""
    if not raw_value:
        return None

    value = raw_value.strip()
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"

    try:
        published = datetime.fromisoformat(value)
    except ValueError:
        return None

    return published.date().isoformat()


def extract_published_date(response):
    """Return the published date from a job detail page, or None if missing."""
    raw_date = response.css(DETAIL_DATE_SELECTOR).get()
    return parse_published_date(raw_date)


def load_seen_links(path=SEEN_JOBS_FILE):
    """Load already-notified job URLs so their detail pages can be skipped."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return set()

    if not isinstance(data, list):
        return set()

    return {item.strip() for item in data if isinstance(item, str) and item.strip()}


class UkJobsSpider(scrapy.Spider):
    name = "uk_jobs"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.target_urls = (
            [url.strip() if isinstance(url, str) else "" for url in TARGET_URLS]
            if isinstance(TARGET_URLS, list)
            else []
        )
        self.seen_links = load_seen_links()
        self.discovered_links = set()
        self.listing_pages_loaded = 0
        self.total_jobs_scraped = 0
        self.seen_jobs_skipped = 0
        self.total_items_yielded = 0

        hostnames = []
        for url in self.target_urls:
            if is_valid_http_url(url):
                hostname = urlparse(url).hostname
                if hostname and hostname not in hostnames:
                    hostnames.append(hostname)
        self.allowed_domains = hostnames

    async def start(self):
        if not self.target_urls:
            raise CloseSpider(
                "TARGET_URLS is empty. Paste the job-listing page URLs inside the "
                "TARGET_URLS list at the top of uk_jobs/spiders/uk_jobs.py."
            )

        for index, url in enumerate(self.target_urls, start=1):
            if not is_valid_http_url(url):
                raise CloseSpider(
                    f"TARGET_URLS entry {index} is empty or invalid. Paste the full "
                    "http(s) job-listing page URL at the top of "
                    "uk_jobs/spiders/uk_jobs.py."
                )

        self.logger.info(
            "Starting UK Jobs crawl for %d listing page(s)...", len(self.target_urls)
        )

        for listing_url in self.target_urls:
            yield self._build_listing_request(listing_url)

    def _build_listing_request(self, listing_url):
        return scrapy.Request(
            url=listing_url,
            callback=self.parse_listing,
            errback=self.handle_request_error,
            meta={
                "playwright": True,
                "playwright_page_goto_kwargs": {"wait_until": "domcontentloaded"},
                "playwright_page_methods": [
                    PageMethod(
                        "wait_for_selector",
                        LISTING_WAIT_SELECTOR,
                        timeout=LISTING_WAIT_TIMEOUT_MS,
                    )
                ],
            },
            dont_filter=True,
        )

    def _build_job_request(self, title, link):
        return scrapy.Request(
            url=link,
            callback=self.parse_job,
            errback=self.handle_request_error,
            cb_kwargs={"title": title, "link": link},
            meta={
                "playwright": True,
                "playwright_page_goto_kwargs": {"wait_until": "domcontentloaded"},
                "playwright_page_methods": [
                    PageMethod(
                        "wait_for_selector",
                        DETAIL_WAIT_SELECTOR,
                        timeout=DETAIL_WAIT_TIMEOUT_MS,
                    )
                ],
            },
        )

    def parse_listing(self, response):
        self.listing_pages_loaded += 1
        jobs = extract_listing_jobs(response)

        self.logger.info(
            "Listing page returned %d job card(s): %s", len(jobs), response.url
        )

        for job in jobs:
            link = job["link"]
            if link in self.discovered_links:
                continue

            self.discovered_links.add(link)
            self.total_jobs_scraped += 1

            if link in self.seen_links:
                self.seen_jobs_skipped += 1
                continue

            self.logger.info("Queueing job details: %s", link)
            yield self._build_job_request(job["title"], link)

    def parse_job(self, response, title, link):
        published_date = extract_published_date(response)

        if not published_date:
            self.logger.warning(
                "No published date found for %s; skipping.", link
            )
            return

        self.total_items_yielded += 1
        yield UkJobItem(
            title=title,
            link=link,
            published_date=published_date,
        )

    def handle_request_error(self, failure):
        request = getattr(failure, "request", None)
        url = request.url if request is not None else "unknown URL"
        self.logger.error("Request failed for %s: %s", url, failure.value)

    def closed(self, reason):
        self.logger.info(
            "Finished. Listing pages: %d/%d | Unique listing jobs: %d | "
            "Skipped seen: %d | Complete items: %d",
            self.listing_pages_loaded,
            len(self.target_urls),
            self.total_jobs_scraped,
            self.seen_jobs_skipped,
            self.total_items_yielded,
        )

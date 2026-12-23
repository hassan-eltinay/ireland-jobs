import asyncio

from playwright.async_api import async_playwright
from scrapy.http import HtmlResponse

from uk_jobs.spiders.uk_jobs import (
    DETAIL_WAIT_SELECTOR,
    DETAIL_WAIT_TIMEOUT_MS,
    LISTING_WAIT_SELECTOR,
    LISTING_WAIT_TIMEOUT_MS,
    PAGE_TIMEOUT_MS,
    TARGET_URLS,
    extract_listing_jobs,
    extract_published_date,
    is_valid_http_url,
)


async def test_spider():
    urls = (
        [url.strip() if isinstance(url, str) else "" for url in TARGET_URLS]
        if isinstance(TARGET_URLS, list)
        else []
    )

    if not urls or any(not is_valid_http_url(url) for url in urls):
        print(
            "TARGET_URLS is empty or contains an invalid URL. Paste both full "
            "http(s) job-listing page URLs at the top of "
            "uk_jobs/spiders/uk_jobs.py first."
        )
        return

    print(f"🚀 Launching Chromium locally for {len(urls)} listing page(s)...")

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()

        try:
            for listing_number, url in enumerate(urls, start=1):
                print(
                    f"\n🌐 Navigating to listing {listing_number}/{len(urls)}: {url}"
                )

                try:
                    await page.goto(
                        url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS
                    )
                    await page.wait_for_selector(
                        LISTING_WAIT_SELECTOR, timeout=LISTING_WAIT_TIMEOUT_MS
                    )
                    listing_html = await page.content()
                    listing_response = HtmlResponse(
                        url=url, body=listing_html, encoding="utf-8"
                    )
                    jobs = extract_listing_jobs(listing_response)
                except Exception as exc:
                    print(f"❌ Listing {listing_number} failed: {exc}")
                    continue

                print(
                    f"📊 Extracted {len(jobs)} jobs from listing "
                    f"{listing_number}/{len(urls)}:"
                )

                for index, job in enumerate(jobs[:10], start=1):
                    print(f" {index}. {job['title']} | {job['link']}")

                if len(jobs) > 10:
                    print(f" ... and {len(jobs) - 10} more.")

                if not jobs:
                    print("❌ No jobs found. Check the listing selectors or the URL.")
                    continue

                first_job = jobs[0]
                print(f"\n🔎 Checking published date on: {first_job['link']}")

                try:
                    await page.goto(
                        first_job["link"],
                        wait_until="domcontentloaded",
                        timeout=PAGE_TIMEOUT_MS,
                    )
                    await page.wait_for_selector(
                        DETAIL_WAIT_SELECTOR, timeout=DETAIL_WAIT_TIMEOUT_MS
                    )
                    detail_html = await page.content()
                    detail_response = HtmlResponse(
                        url=first_job["link"], body=detail_html, encoding="utf-8"
                    )

                    published_date = extract_published_date(detail_response)
                    print(f"📅 Published date: {published_date or 'NOT FOUND'}")
                except Exception as exc:
                    print(f"❌ Could not check job detail page: {exc}")

        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(test_spider())
